"""memurlar.net ilan bölümü (ilan.memurlar.net): kurumların kendi açtığı ilanlar.

memurlar.net resmî bir kaynak değil, bir haber sitesidir. Bu yüzden:
  - Yalnızca kaynağı belli ilanlar alınır: kaynağı İŞKUR ya da Resmî Gazete olanlar veya metninde
    kurumun resmî sitesi (.gov.tr, .bel.tr, .edu.tr, .tsk.tr, .pol.tr, .k12.tr) geçenler.
  - Ekranda "memurlar.net (haber)" diye ayrıca belirtilir.
  - ilan.gov.tr / Kariyer Kapısı'nda zaten bulunan ilanlar eklenmez (kaynaklar.py ayıklar).
robots.txt kurallarına uyulur (yalnızca kategori ve ilan sayfaları okunur), istekler yavaş ve azdır.
"""
import html
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import ayristir as A

ANA = "https://ilan.memurlar.net"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) KPSS-Ilan-Takip/1.0"
KATEGORILER = [  # KPSS ile iş başvurusu / işçi alımı olanlar (akademik, öğrenci, burs vb. alınmaz)
    "kpss-b-ilanlari", "4b-ilanlari", "mahalli-ilanlari", "kpss-a-ilanlari", "daimi-isci-ilanlari",
    "gecici-isci-ilanlari", "sydv-ilanlari", "askeri-ilanlar", "engelli-ilanlari", "lakinma-ajansi", "genel-ilanlar",
]
HARIC_BASLIK = re.compile(r"öğretim (üyesi|görevlisi|elemanı)|araştırma görevlisi|akademik|öğrenci|burs|yatay geçiş|"
                          r"yüksek lisans|doktora|sertifika|lisansüstü|özel okul|yarışma", re.I)
RESMI_ALAN = re.compile(r"\b[\w.-]+\.(?:gov|bel|edu|tsk|pol|k12)\.tr\b", re.I)
GUN_SINIRI = 60  # bundan eski ilanlar okunmaz


def _indir(url, zaman=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    son = None
    for deneme in range(3):
        try:
            with urllib.request.urlopen(req, timeout=zaman) as r:
                ham = r.read()
                tur = r.headers.get("Content-Type", "")
            m = re.search(r"charset=([\w-]+)", tur) or re.search(rb"charset=([\w-]+)", ham[:3000])
            kod = m.group(1) if m else "iso-8859-9"
            kod = kod.decode() if isinstance(kod, bytes) else kod
            return ham.decode(kod, "replace")
        except Exception as e:
            son = e
            time.sleep(1.5 * (deneme + 1))
    raise son


def _tarih(s):
    m = re.search(r"(\d{1,2})\s+(ocak|şubat|mart|nisan|mayıs|haziran|temmuz|ağustos|eylül|ekim|kasım|aralık)\s+(20\d\d)", A.tr_lower(s or ""))
    if not m:
        return None
    try:
        return date(int(m.group(3)), A.AYLAR[m.group(2)], int(m.group(1)))
    except ValueError:
        return None


def kategori_ilanlari(kategori):
    """Kategori sayfasının ANA listesindeki ilanlar: [(id, yol, başlık, tarih)] (yan kutular alınmaz)."""
    t = _indir(f"{ANA}/kategori/{kategori}/?Expire=false")
    bas = t.find('<div class="content-items list">')
    if bas < 0:
        return []
    son = t.find("</div> </div> </div>", bas)
    blok = t[bas: son if son > 0 else bas + 200000]
    out = []
    for yol, baslik, zaman in re.findall(r'<a class="[^"]*\bitem\b[^"]*" href="(/ilan/\d+/[^"]+)" title="([^"]+)".*?datetime="([^"]+)"', blok, re.S):
        no = re.search(r"/ilan/(\d+)/", yol).group(1)
        try:
            g = date.fromisoformat(zaman[:10])
        except ValueError:
            continue
        out.append((no, yol, html.unescape(baslik).strip(), g))
    return out


def ilan_detay(no, yol, onbellek):
    anahtar = f"mn_{no}"
    d = onbellek.al(anahtar)
    if d is None:
        t = _indir(ANA + yol)
        bas = t.find('class="content-detail panel"')
        if bas < 0:
            raise RuntimeError("ilan sayfası beklenen yapıda değil")
        parca = t[bas: bas + 300000]
        for bitis in ("ÇOK OKUNANLAR", 'class="content-items list narrow"', "BUGÜNE AİT İLANLAR"):
            k = parca.find(bitis)
            if k > 0:
                parca = parca[:k]
        bas_html = parca[parca.find(">") + 1:]
        tablolar, metin = A.html_coz(bas_html)
        linkler = re.findall(r'href="(https?://[^"]+)"', bas_html)
        d = {"metin": metin, "tablolar": tablolar, "linkler": linkler}
        onbellek.koy(anahtar, d)
        time.sleep(0.4)
    return d


def _ust_bilgi(metin):
    """Sayfa başındaki 'Son başvuru tarihi …', 'Kaynak : …', 'İlan Giriş : …' bilgileri."""
    son = re.search(r"Son başvuru tarihi\s*:?\s*([^\n.]{6,30})", metin, re.I)
    kaynak = re.search(r"Kaynak\s*:\s*([^\n]{2,60})", metin)
    giris = re.search(r"İlan Giriş\s*:\s*([^\n,]{6,30})", metin)
    return (_tarih(son.group(1)) if son else None,
            A.bosluk(kaynak.group(1)) if kaynak else "",
            _tarih(giris.group(1)) if giris else None)


def _govde(metin):
    """Gezinme/paylaşım satırlarını atıp ilan metnini döndürür."""
    k = metin.find("Abone Ol")
    g = metin[k + len("Abone Ol"):] if k >= 0 else metin
    g = re.sub(r"document\.addEventListener.*|googletag\.cmd.*", "", g)
    return g.strip()


def _kurum(baslik):
    # "Erzincan Çayırlı Belediyesi 1 İşçi Alacak" → "Erzincan Çayırlı Belediyesi"; sayı yoksa "… alacak" kısmı atılır
    k = re.split(r"\s+\d", baslik, maxsplit=1)[0]
    k = re.sub(r"\s+(alacak|alıyor|alım ilanı)\.?\s*$", "", k, flags=re.I)
    return k.strip(" ,:-")


def _adet(baslik):
    m = re.search(r"(?<!\d)(\d{1,3}(?:\.\d{3})*|\d+)\s+(?:bin\s+)?(?:\w+\s+){0,3}?(?:personel|işçi|memur|uzman|müfettiş|zabıta|polis|bekçi|"
                  r"itfaiye|şoför|mühendis|tekniker|teknisyen|hemşire|avukat|sağlık|erbaş|er\b|subay|astsubay|kaymakam|kontrolör|"
                  r"denetçi|aday|güvenlik|koruma|destek|engelli|daimi|geçici|sürekli|eleman|görevli)", A.tr_lower(baslik))
    if not m:
        return None
    v = int(m.group(1).replace(".", ""))
    if re.search(r"\bbin\b", A.tr_lower(baslik[m.start(): m.end()])):
        v *= 1000
    return v if 0 < v < 100000 else None


def topla(onbellek, bugun, ilerleme=lambda s: None):
    """Kaynağı belli, süresi dolmamış memurlar.net ilanları (ilan sözlükleri; tekrar ayıklama kaynaklar.py'de)."""
    sinir = bugun - timedelta(days=GUN_SINIRI)
    adaylar = {}
    for kat in KATEGORILER:
        try:
            for no, yol, baslik, g in kategori_ilanlari(kat):
                if g < sinir or HARIC_BASLIK.search(baslik):
                    continue
                adaylar.setdefault(no, {"no": no, "yol": yol, "baslik": baslik, "tarih": g, "kategoriler": []})["kategoriler"].append(kat)
        except Exception:
            continue  # bir kategori okunamazsa diğerleri yine gelsin
        time.sleep(0.3)

    # ayrıntı sayfaları (aynı anda en fazla 3; okunanlar diskte kayıtlı)
    eksik = [a for a in adaylar.values() if onbellek.al(f"mn_{a['no']}") is None]
    with ThreadPoolExecutor(max_workers=3) as havuz:
        for a, g in [(a, havuz.submit(ilan_detay, a["no"], a["yol"], onbellek)) for a in eksik]:
            try:
                g.result()
            except Exception:
                pass

    ilanlar = []
    for a in adaylar.values():
        d = onbellek.al(f"mn_{a['no']}")
        if not d:
            continue
        son, kaynak, giris = _ust_bilgi(d["metin"])
        if son and son < bugun:
            continue  # süresi dolmuş
        if not son and (giris or a["tarih"]) < bugun - timedelta(days=30):
            continue  # son tarihi yazmayan eski ilan
        govde = _govde(d["metin"])
        # --- güven kontrolü: kaynak belli mi?
        kl = A.tr_lower(kaynak)
        alanlar = sorted({x.lower() for x in RESMI_ALAN.findall(govde)} | {x.lower() for l in d.get("linkler", []) for x in RESMI_ALAN.findall(l)})
        if "işkur" in kl or "iskur" in kl:
            resmi = "İŞKUR"
        elif "resmi gazete" in kl or "resmî gazete" in kl:
            resmi = "Resmî Gazete"
        elif alanlar:
            resmi = alanlar[0]
        else:
            continue  # kaynağı belirsiz: alınmaz

        # sitenin kategorileri birbirine karışabildiği için işçi ilanı olup olmadığına başlık ve kaynağa bakılır
        isci = bool(re.search(r"işçi", A.tr_lower(a["baslik"]))) or resmi == "İŞKUR"
        pt = A.puan_turleri(govde)
        asgari = A.asgari_puan(govde)
        il = A.il_bul(a["baslik"]) or A.il_bul(govde[:400])
        pozlar = A.tablolardan_pozisyonlar(d.get("tablolar") or [])
        if not pozlar:
            pozlar = [{"unvan": re.sub(r"\s*(alacak|alıyor|alım ilanı)\.?\s*$", "", a["baslik"], flags=re.I) or a["baslik"],
                       "adet": _adet(a["baslik"]), "puan_turleri": pt[:], "seviye": [], "asgari_puan": asgari,
                       "yer": "", "il": il, "ilan_geneli": True}]
            if pt:  # puan türü okunduysa mezuniyet seviyesi ondan belirlenir (P94→lise, P93→önlisans, P3/P1-48→lisans)
                pozlar[0]["seviye"] = list(dict.fromkeys(s for s in (A.seviye_puanturunden(p) for p in pt) if s))
            elif not isci:
                pozlar[0]["seviye"] = A.seviye_metinden(govde[:3000])
        ilanlar.append({
            "id": "M" + a["no"],
            "ilan_no": None,
            "kurum": _kurum(a["baslik"]),
            "baslik": a["baslik"],
            "kategori": ", ".join(a["kategoriler"]),
            "isci": isci,
            "il": il,
            "yayim": (giris or a["tarih"]).isoformat(),
            "son_basvuru": son.isoformat() if son else None,
            "son_kesin": bool(son),
            "kaynak": f"memurlar.net (haber sitesi) – resmî kaynak: {resmi}",
            "kaynak_link": ANA + a["yol"],
            "basvuru_link": "https://esube.iskur.gov.tr/" if resmi == "İŞKUR" else None,
            "basvuru_baslangic": None,
            "metin": govde[:60000],
            "sartlar": A.ilan_sartlari(govde),
            "pozisyonlar": pozlar,
            "haber_kaynagi": True,
        })
    return ilanlar
