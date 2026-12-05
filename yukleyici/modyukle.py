#!/usr/bin/env python3
"""modyukle <platform> <proje> <jar> [--prova] [--incele] [--kaynak=<çalışma alanı>] [--dosya-adi=<ad.jar>] [--etiket=<tag>]

platform : modrinth | github | curseforge | nexus | hepsi   (virgülle birden fazla: modrinth,github)
proje    : proje adı, örn. ardinyos_biomes  (Modrinth slug'ı ve GitHub repo adı: ardinyos-biomes)
jar      : yüklenecek jar dosyası

modyukle readme <proje> [--prova] [--evet]
    GitHub reposunun README.md'sini ve açıklamasını aciklamalar/<proje>.txt'ten yazar (yeni repo açılırken ve her
    GitHub yüklemesinde otomatik yapılır; elle düzenlenmiş README'ye --evet olmadan dokunulmaz).

modyukle sayfa <proje> [--prova] [--evet]
    aciklamalar/<proje>.txt (Markdown) dosyasını Nexus BBCode'una çevirip Nexus mod sayfasının kısa + tam açıklamasını
    günceller. --prova: yalnızca önizleme. --evet: onay sormadan gönder.

modyukle anahtar [MODRINTH_TOKEN|CURSEFORGE_TOKEN|NEXUS_TOKEN] [--sil]
    API anahtarını gizli olarak sorar ve sistemin anahtar kasasına kaydeder (kasa yoksa yalnızca senin okuyabildiğin,
    şifresiz bir dosyaya). Ad verilmezse hangi anahtarların kayıtlı olduğunu (maskeli) gösterir. --sil: anahtarı siler.
--kaynak ile gönderilen kaynak kodda kayıtlı bir anahtar ya da token kalıbı bulunursa hiçbir şey gönderilmez.

Proje yoksa oluşturur (Modrinth: taslak, GitHub: repo). Varsa yenisini oluşturmaz, sadece sürüm yükler.
CurseForge'da proje API ile oluşturulamaz: sitede açıp ID'sini bir kez girmen gerekir.
Nexus Mods: mod sayfasını sitede sen açarsın; sayfanın adresini (nexusmods.com/minecraft/mods/123) bir kez girersin,
  sonra dosya/sürüm yükleme Nexus v3 API ile yapılır (anahtar: NEXUS_TOKEN, https://www.nexusmods.com/settings/api-keys).
Bilgiler (ad, sürüm, MC sürümü, bağımlılıklar) jar'ın içindeki META-INF/*.mods.toml'dan okunur.

Modrinth'te yüklemeden sonra: sürümün ortamı (client/server) ayarlanır (ayarlar.properties → ortam=,
varsayılan client_and_server) ve proje taslaksa incelemeye göndermek istenip istenmediği sorulur.
--incele : sormadan incelemeye gönder.
--etiket=TAG : GitHub release etiketi (varsayılan: v<sürüm>).
--surum=X : Sürüm numarası (varsayılan: jar'daki mods.toml'dan okunur; jar yanlış sürüm yazıyorsa kullan).
--dosya-adi=AD : Platformlara yüklenecek jar dosyasının adı (varsayılan: jar'ın kendi adı).
--kaynak=DIR : GitHub'a jar'ın yanında çalışma alanının kaynak kodunu da gönderir.
Ortam değerleri: client_and_server, client_only, client_only_server_optional, server_only,
                 server_only_client_optional, singleplayer_only, dedicated_server_only, client_or_server
"""
import base64, fnmatch, hashlib, json, os, re, subprocess, sys, tempfile, time, tomllib, uuid, zipfile
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

DIZIN = Path(__file__).resolve().parent
sys.path.insert(0, str(DIZIN))
import anahtarlar  # noqa: E402  (API keys: OS keyring / fallback file)
UA = "ArdinyoGitHub/mod-yukleyici/1.0"
MR = "https://api.modrinth.com/v2"
PLATFORMLAR = ["modrinth", "github", "curseforge", "nexus"]
SISTEM_BAGIMLILIKLARI = {"neoforge", "forge", "minecraft", "java", "fabricloader", "fabric", "quilt_loader"}


DIL = os.environ.get("MODYUKLE_LANG", "tr")   # GUI "en" / "tr" iletir; terminalde varsayılan Türkçe


def t(tr, en):
    return en if DIL == "en" else tr


def evet(cevap):
    return cevap.strip().lower() in ("e", "evet", "y", "yes")


def hata(msg):
    print(f"{t('HATA', 'ERROR')}: {msg}", file=sys.stderr)
    sys.exit(1)


_anahtar_onbellek = {}


def anahtar(ad):
    """API anahtarı (ortam değişkeni ya da kasa). Bu sürecin ortamına HİÇ yazılmaz: yalnızca ona ihtiyacı olan
    alt sürece (Gradle) açıkça verilir; gh, git, fish anahtarsız çalışır."""
    if ad not in _anahtar_onbellek:
        _anahtar_onbellek[ad] = anahtarlar.oku(ad)
    return _anahtar_onbellek[ad]


def sor(soru, varsayilan=""):
    if os.environ.get("MODYUKLE_GUI"):
        # GUI (modyukle_gui.py) bu satırı yakalayıp pencere açar, cevabı stdin'e tek satır yazar.
        print("\x1eSOR " + json.dumps({"soru": soru.strip(), "varsayilan": varsayilan}), flush=True)
        cevap = sys.stdin.readline().strip()
        if cevap == "__MODYUKLE_IPTAL__":   # MCP sunucusu: cevap verilmedi → temiz çık (finally blokları çalışsın)
            hata(t("Soru cevaplanmadı, işlem durduruldu.", "Question was not answered; stopped."))
        return cevap or varsayilan
    try:
        cevap = input(f"{soru}{f' [{varsayilan}]' if varsayilan else ''}: ").strip()
    except EOFError:
        cevap = ""
    return cevap or varsayilan


# ---------- ayarlar.properties (basit, yorumları korur) ----------
def _satirlar(metin):
    # Yalnızca \n ile böl: splitlines() \u2028, \x85 gibi karakterlerde de bölerdi ve Java (build.gradle) dosyayı
    # Python'dan farklı okurdu.
    return [s.rstrip("\r") for s in metin.split("\n")]


def ayar_oku(yol):
    d = {}
    if yol.exists():
        for satir in _satirlar(yol.read_text("utf-8")):
            if "=" in satir and not satir.lstrip().startswith("#"):
                k, v = satir.split("=", 1)
                d[k.strip()] = v.strip()
    return d


def ayar_yaz(yol, d):
    satirlar = _satirlar(yol.read_text("utf-8")) if yol.exists() else []
    while satirlar and not satirlar[-1]:
        satirlar.pop()
    kalan = dict(d)
    for i, s in enumerate(satirlar):
        if "=" in s and not s.lstrip().startswith("#"):
            k = s.split("=", 1)[0].strip()
            if k in kalan:
                satirlar[i] = f"{k}={kalan.pop(k)}"
    satirlar += [f"{k}={v}" for k, v in kalan.items()]
    yol.write_text("\n".join(satirlar) + "\n", "utf-8")


# Değerler komutlara ve adreslere girer: biçimleri sıkı denetlenir (ör. "-" ile başlayan repo adı gh'ye seçenek olurdu).
_BAGIMLILIK = r"[A-Za-z0-9_., -]{0,500}"
AYAR_KURALLARI = {
    "modrinth_id": r"[A-Za-z0-9]{1,16}",
    "curseforge_id": r"[0-9]{1,10}",
    "github_repo": r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.\.?$)[A-Za-z0-9._-]{1,100}",
    "github_dal": r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._/-]{0,99}",
    "ortam": r"[a-z_]{1,40}",
    "gerekli": _BAGIMLILIK, "istege_bagli": _BAGIMLILIK,
    "gerekli_curseforge": _BAGIMLILIK, "istege_bagli_curseforge": _BAGIMLILIK,
    "nexus_oyun": r"[a-z0-9_-]{1,50}",
    "nexus_mod": r"[0-9]{1,10}",
    "nexus_file_id": r"[0-9]{1,12}",
    "nexus_dosya_adi": r"[ -\[\]-~]{1,100}",   # yazdırılabilir ASCII, ters bölü yok
    "nexus_kategori": r"[a-z_]{1,30}",
    "nexus_surum_guncelle": r"true|false",
    "nexus_eskiyi_arsivle": r"true|false",
    "mc_surumu": r"[0-9][0-9.]{0,20}",
}


def ayar_sorunlari(ayar):
    return [f"{k}={v!r}" for k, v in ayar.items() if v and k in AYAR_KURALLARI and not re.fullmatch(AYAR_KURALLARI[k], v)]


def ayar_dosyasi_sorunlari(yol):
    """build.gradle dosyayı java.util.Properties ile okur: Python'un gördüğünden farklı bir şey görmesin diye
    yalnızca düz `anahtar=değer` satırlarına izin verilir (ters bölü, ':'/boşluk ayırıcı, devam satırı yok)."""
    if not yol.exists():
        return []
    sorunlar = []
    for no, satir in enumerate(_satirlar(yol.read_text("utf-8")), 1):
        # Ham satır denetlenir (strip yok): Python'un sildiği ama Java'nın koruduğu karakterler (sondaki \t, \x1c…)
        # ya da '=' çevresindeki boşluklar iki tarafın farklı değer görmesine yol açardı.
        if re.search(r"[\x00-\x1f\x7f]", satir):
            sorunlar.append(t(f"satır {no} (kontrol karakteri)", f"line {no} (control character)"))
            continue
        s = satir.lstrip(" ")
        if not s or s.startswith(("#", "!")):   # boş satır ya da yorum (Java'da da; yorum satırı devam etmez)
            continue
        if "\\" in s or not s.isascii() or not re.fullmatch(r"[A-Za-z0-9_.]+=(?:[!-~](?:[ -~]*[!-~])?)?", s):
            sorunlar.append(t(f"satır {no}", f"line {no}"))
    return sorunlar


def ayar_dosyasi_dogrula(yol):
    sorunlar = ayar_dosyasi_sorunlari(yol)
    if sorunlar:
        hata(t(f"{yol}: yalnızca düz 'anahtar=değer' satırları olabilir (ters bölü, ':' ayırıcı, ASCII dışı yok): {', '.join(sorunlar)}",
               f"{yol}: only plain 'key=value' lines are allowed (no backslash, ':' separator or non-ASCII): {', '.join(sorunlar)}"))


def ayar_dogrula(ayar, yol=""):
    sorunlar = ayar_sorunlari(ayar)
    if sorunlar:
        hata(t(f"Geçersiz ayar {yol}: {', '.join(sorunlar)}", f"Invalid setting {yol}: {', '.join(sorunlar)}"))


# ---------- jar bilgileri ----------
def jar_bilgisi(jar):
    with zipfile.ZipFile(jar) as z:
        adlar = [n for n in z.namelist() if re.fullmatch(r"META-INF/(neoforge\.)?mods\.toml", n)]
        if not adlar:
            hata(t(f"{jar} içinde META-INF/neoforge.mods.toml yok (NeoForge modu mu?)", f"No META-INF/neoforge.mods.toml in {jar} (is it a NeoForge mod?)"))
        yukleyici = "neoforge" if "neoforge" in adlar[0] else "forge"
        toml = tomllib.loads(z.read(adlar[0]).decode("utf-8"))
        manifest = z.read("META-INF/MANIFEST.MF").decode("utf-8", "ignore") if "META-INF/MANIFEST.MF" in z.namelist() else ""
    mod = toml["mods"][0]
    modid = mod["modId"]
    surum = mod.get("version", "")
    if "${" in surum or not surum:
        m = re.search(r"Implementation-Version:\s*(\S+)", manifest)
        surum = m.group(1) if m else hata(t("Jar'da sürüm bulunamadı", "No version found in the jar"))
    bag = toml.get("dependencies", {}).get(modid, [])
    mc = next((d.get("versionRange", "") for d in bag if d.get("modId") == "minecraft"), "")
    mc_surumleri = re.findall(r"\d+(?:\.\d+)+", mc)
    if not mc_surumleri:
        m = re.search(r"-(\d+(?:\.\d+)+)\.jar$", jar.name)
        mc_surumleri = [m.group(1)] if m else []
    if not mc_surumleri:
        hata(t("Minecraft sürümü jar'dan okunamadı", "Could not read the Minecraft version from the jar"))
    gerekli = [d["modId"] for d in bag
               if d.get("modId") not in SISTEM_BAGIMLILIKLARI
               and (d.get("type", "").lower() == "required" or d.get("mandatory") is True)]
    istege = [d["modId"] for d in bag
              if d.get("modId") not in SISTEM_BAGIMLILIKLARI and d.get("type", "").lower() == "optional"]
    yan = {d.get("side", "BOTH") for d in bag if d.get("modId") == "minecraft"}
    return {
        "modid": modid, "ad": mod.get("displayName", modid), "surum": surum,
        "aciklama": (mod.get("description") or "").strip(),
        "mc": mc_surumleri[0], "yukleyici": yukleyici,
        "gerekli": gerekli, "istege": istege, "sadece_sunucu": yan == {"SERVER"},
        "lisans": toml.get("license", ""),
    }


# ---------- Modrinth ----------
def mr_istek(yol, yontem="GET", veri=None, basliklar=None, yetkili=True, api=MR):
    h = {"User-Agent": UA, **(basliklar or {})}
    req = urllib.request.Request(api + yol, data=veri, method=yontem, headers=h)
    if yetkili and anahtar("MODRINTH_TOKEN"):
        # "unredirected": urllib does not copy it to a redirect target (another host / plain http)
        req.add_unredirected_header("Authorization", anahtar("MODRINTH_TOKEN"))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        govde = e.read()
        try:
            return e.code, json.loads(govde)
        except Exception:
            return e.code, {"error": govde.decode("utf-8", "ignore")}


def mr_slug_var_mi(slug):
    kod, _ = mr_istek(f"/project/{slug}", yetkili=False)
    return kod == 200


def mr_proje_hazirla(proje, slug, bilgi, ayar, prova=False):
    if ayar.get("modrinth_id"):
        print(t(f"  Modrinth: proje zaten kayıtlı ({ayar['modrinth_id']}), yenisi oluşturulmayacak.", f"  Modrinth: project already registered ({ayar['modrinth_id']}), not creating a new one."))
        return ayar["modrinth_id"]
    kod, p = mr_istek(f"/project/{slug}")
    if kod == 200:
        _, uyeler = mr_istek(f"/project/{p['id']}/members", yetkili=False)
        sahipler = ", ".join(u["user"]["username"] for u in (uyeler or []))
        print(t(f"  Modrinth'te '{slug}' zaten var: {p['title']} (sahibi: {sahipler})", f"  '{slug}' already exists on Modrinth: {p['title']} (owner: {sahipler})"))
        if not evet(sor(t("  Bu senin projen mi? Ona yükleyeyim mi? (e/h)", "  Is this your project? Upload to it? (y/n)"), t("h", "n"))):
            hata(t("Başka bir proje adı seç.", "Choose a different project name."))
        return p["id"]
    if prova:
        print(t(f"  (prova) Modrinth'te '{slug}' yok, gerçek çalıştırmada taslak proje oluşturulacak.", f"  (dry run) '{slug}' not on Modrinth; a draft project will be created on a real run."))
        return ""
    if not anahtar("MODRINTH_TOKEN"):
        hata(t("MODRINTH_TOKEN tanımlı değil", "MODRINTH_TOKEN is not set"))
    print(t(f"  Modrinth'te '{slug}' yok, taslak proje oluşturulacak.", f"  '{slug}' not on Modrinth, creating a draft project."))
    kisa, govde_metni = "", ""
    aciklama_dosyasi = DIZIN.parent / "aciklamalar" / f"{proje}.txt"
    if aciklama_dosyasi.exists():
        metin = aciklama_dosyasi.read_text("utf-8")
        ust, _, govde_metni = metin.partition("\n---\n")
        kisa = ust.replace("Short description:", "").strip()
        print(t(f"  Sayfa açıklaması {aciklama_dosyasi.name} dosyasından alınacak.", f"  Page description will be taken from {aciklama_dosyasi.name}."))
    aciklama = sor(t("  Kısa açıklama", "  Short description"), kisa or bilgi["aciklama"][:200] or f"{bilgi['ad']} - Minecraft {bilgi['yukleyici']} mod")
    kategoriler = sor(t("  Kategoriler, virgülle (worldgen, adventure, decoration, food, magic, technology, utility...)", "  Categories, comma-separated (worldgen, adventure, decoration, food, magic, technology, utility...)"), "adventure")
    lisans = sor(t("  Lisans (SPDX, örn. MIT; boş = All Rights Reserved)", "  License (SPDX, e.g. MIT; empty = All Rights Reserved)"), "LicenseRef-All-Rights-Reserved")
    veri = {
        "slug": slug, "title": bilgi["ad"], "description": aciklama,
        "categories": [k.strip() for k in kategoriler.split(",") if k.strip()], "additional_categories": [],
        "client_side": "optional" if bilgi["sadece_sunucu"] else "required", "server_side": "required",
        "body": govde_metni.strip() or f"# {bilgi['ad']}\n\n{aciklama}\n", "project_type": "mod", "initial_versions": [],
        "is_draft": True, "license_id": lisans,
        "issues_url": None, "source_url": None, "wiki_url": None, "discord_url": None, "donation_urls": [],
    }
    sinir = uuid.uuid4().hex
    govde = (f"--{sinir}\r\nContent-Disposition: form-data; name=\"data\"\r\nContent-Type: application/json\r\n\r\n"
             f"{json.dumps(veri)}\r\n--{sinir}--\r\n").encode()
    kod, cevap = mr_istek("/project", "POST", govde, {"Content-Type": f"multipart/form-data; boundary={sinir}"})
    if kod not in (200, 201):
        if "slug" in json.dumps(cevap).lower():
            hata(t(f"'{slug}' adresi Modrinth'te alınmış (belki senin taslağın?). Taslaksa ID'sini "
                   f"modlar/{proje}/ayarlar.properties içine modrinth_id= olarak yaz. Cevap: {cevap}",
                   f"'{slug}' is taken on Modrinth (maybe your own draft?). If it is, put its ID into "
                   f"modlar/{proje}/ayarlar.properties as modrinth_id=. Response: {cevap}"))
        hata(t(f"Modrinth projesi oluşturulamadı ({kod}): {cevap}", f"Could not create the Modrinth project ({kod}): {cevap}"))
    print(t(f"  Oluşturuldu: https://modrinth.com/mod/{slug}  (taslak — sitede simge ekle ve 'Submit for review' de)", f"  Created: https://modrinth.com/mod/{slug}  (draft — add an icon on the site and click 'Submit for review')"))
    return cevap["id"]


def mr_surum_var_mi(proje_id, surum):
    kod, surumler = mr_istek(f"/project/{proje_id}/version")
    return kod == 200 and any(v["version_number"] == surum for v in surumler)


MR3 = "https://api.modrinth.com/v3"


def mr_ortam_ayarla(proje_id, surum, ortam):
    """Yükleme eklentisi v2 kullandığı için sürümün 'environment' alanı 'unknown' kalıyor; v3 ile düzelt."""
    kod, surumler = mr_istek(f"/project/{proje_id}/version", api=MR3)
    v = next((v for v in (surumler or []) if v.get("version_number") == surum), None) if kod == 200 else None
    if not v:
        print(t(f"  UYARI: Modrinth'te {surum} sürümü bulunamadı, ortam ayarlanamadı.", f"  WARNING: version {surum} not found on Modrinth, could not set the environment."))
        return
    if v.get("environment") == ortam:
        print(t(f"  Modrinth ortamı: {ortam} (zaten ayarlı)", f"  Modrinth environment: {ortam} (already set)"))
        return
    kod, cevap = mr_istek(f"/version/{v['id']}", "PATCH", json.dumps({"environment": ortam}).encode(),
                          {"Content-Type": "application/json"}, api=MR3)
    if kod in (200, 204):
        print(t(f"  Modrinth ortamı ayarlandı: {ortam}", f"  Modrinth environment set: {ortam}"))
    else:
        print(t(f"  UYARI: ortam ayarlanamadı ({kod}): {cevap}  — ayarlar.properties → ortam= değerini kontrol et.", f"  WARNING: could not set the environment ({kod}): {cevap}  — check ortam= in ayarlar.properties."))


def mr_incelemeye_gonder(proje_id, otomatik):
    kod, p = mr_istek(f"/project/{proje_id}")
    if kod != 200:
        return
    durum = p.get("status")
    if durum != "draft":
        aciklama = {"processing": t("incelemede", "in review"), "approved": t("yayında", "published"),
                    "rejected": t("reddedildi", "rejected"), "withheld": t("geri tutuldu", "withheld"),
                    "unlisted": t("liste dışı", "unlisted")}.get(durum, durum)
        print(t(f"  Modrinth proje durumu: {aciklama}", f"  Modrinth project status: {aciklama}"))
        return
    eksik = []
    if not p.get("icon_url"):
        eksik.append(t("simge", "icon"))
    if len(p.get("body") or "") < 100:
        eksik.append(t("sayfa açıklaması", "page description"))
    if eksik:
        print(t(f"  Not: projede eksik var ({', '.join(eksik)}). Modrinth incelemesinde sorun çıkarabilir.", f"  Note: the project is missing: {', '.join(eksik)}. This may cause problems in Modrinth review."))
    if not otomatik and not evet(sor(t("  Proje taslak. İncelemeye göndereyim mi? (e/h)", "  The project is a draft. Submit it for review? (y/n)"), t("h", "n"))):
        print(t(f"  Gönderilmedi. Sonra: https://modrinth.com/project/{proje_id} → Submit for review", f"  Not submitted. Later: https://modrinth.com/project/{proje_id} → Submit for review"))
        return
    kod, cevap = mr_istek(f"/project/{proje_id}", "PATCH", json.dumps({"status": "processing"}).encode(),
                          {"Content-Type": "application/json"})
    if kod in (200, 204):
        print(t("  Modrinth: proje incelemeye gönderildi.", "  Modrinth: project submitted for review."))
    else:
        print(t(f"  UYARI: incelemeye gönderilemedi ({kod}): {cevap}", f"  WARNING: could not submit for review ({kod}): {cevap}"))


def mr_bagimliliklari_dogrula(modidler):
    gecerli = []
    for m in modidler:
        if mr_slug_var_mi(m) or mr_slug_var_mi(m.replace("_", "-")):
            gecerli.append(m if mr_slug_var_mi(m) else m.replace("_", "-"))
        else:
            print(t(f"  UYARI: bağımlılık '{m}' Modrinth'te bulunamadı, eklenmedi "
                    f"(doğru slug'ı ayarlar.properties → gerekli= içine yazabilirsin).",
                    f"  WARNING: dependency '{m}' not found on Modrinth, not added "
                    f"(you can put the correct slug into gerekli= in ayarlar.properties)."))
    return gecerli


# ---------- GitHub ----------
def alt_ortam():
    """Environment for gh/git: without the Modrinth/CurseForge/Nexus keys (they do not need them)."""
    return anahtarlar.temiz_ortam(github=True)


def gh(*args, sessiz=True):
    return subprocess.run(["gh", *args], capture_output=sessiz, text=True, env=alt_ortam())


KAYNAK_ATLA_DIZIN = {".git", "build", ".gradle", "run", "runs", "out", ".idea", ".vscode", ".mcreator", "__pycache__", "node_modules", "logs", "MCreator", "bin", ".settings", ".eclipse"}
KAYNAK_ATLA_DOSYA = {".classpath", ".project", ".directory", ".DS_Store", "Thumbs.db"}
KAYNAK_ATLA_UZANTI = (".jar", ".class", ".log", ".bak_mcreator_credit", ".bak")
KAYNAK_KOK_RESIM = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".psd", ".kra", ".xcf")  # kökteki referans/taslak resimler
KAYNAK_TOPLAM_SINIRI = 200 * 1024 * 1024
KAYNAK_HARIC = set()  # --haric=klasor,yol/dosya (çalışma alanına göre klasör ya da dosya yolları)
# Kaynak kod HERKESE AÇIK repoya gider: anahtar/kimlik dosyaları hiçbir zaman gönderilmez (dosya adına göre).
KAYNAK_GIZLI_DOSYA = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx", "*.kwl",
                      "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", "_netrc", ".npmrc", ".pypirc",
                      ".git-credentials", "fish_variables", "local.properties", "credentials.json",
                      "client_secret*.json", "service-account*.json", "keys.json", "*.gpg", "secring.*", "*.kbx",
                      "pubring.kbx", "trustdb.gpg")
# İçerikte bunlar bulunursa gönderim tamamen durur (değer asla yazdırılmaz).
GIZLI_KALIPLAR = [
    ("Modrinth token", re.compile(rb"mrp_[A-Za-z0-9]{30,}")),
    ("GitHub token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})")),
    ("private key", re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("CurseForge API key", re.compile(rb"\$2a\$10\$[A-Za-z0-9./]{53}")),
    ("GitLab token", re.compile(rb"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("Discord webhook", re.compile(rb"discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]{30,}")),
    ("AWS access key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("token/API key setting", re.compile(rb"(?i)(?:curseforge|modrinth|nexus|github|gh|cf|mr)[_.-]?(?:api[_.-]?)?"
                                         rb"(?:token|key|secret)[\"']?\s*[=:]\s*[\"']?[A-Za-z0-9_\-]{16,}")),
]
# Gradle ayar dosyalarında parola (ör. signing.password=...) — yalnızca bu dosyalarda aranır (dil dosyalarında
# "password" kelimesi normal metin olabilir).
GIZLI_PAROLA = re.compile(rb"(?im)^\s*[A-Za-z0-9_.]*(?:password|passwd|passphrase)\s*[=:]\s*[^\s$]\S{3,}")
GIZLI_PAROLA_DOSYA = (".properties", ".env", ".ini", ".cfg")   # düz anahtar=değer dosyaları
GIZLI_TARAMA_SINIRI = 5 * 1024 * 1024   # bundan büyük dosyalarda yalnızca kayıtlı anahtarların kendisi aranır


def _haric_mi(goreli):
    yol = goreli.as_posix()
    return any(yol == h or yol.startswith(h + "/") for h in KAYNAK_HARIC)


def kaynak_dosyalari(kok, gizli_atlanan=None):
    """Kaynak koddan GitHub'a gidecek dosyalar (derleme çıktıları, IDE dosyaları, yedekler, kökteki resimler ve
    anahtar/kimlik dosyaları hariç). Adı yüzünden atlanan gizli dosyalar gizli_atlanan listesine eklenir."""
    for yol in sorted(kok.rglob("*")):
        goreli = yol.relative_to(kok)
        if not yol.is_file() or yol.is_symlink() or KAYNAK_ATLA_DIZIN & set(goreli.parts[:-1]) or _haric_mi(goreli):
            continue
        if yol.name in KAYNAK_ATLA_DOSYA or (len(goreli.parts) == 1 and yol.suffix.lower() in KAYNAK_KOK_RESIM):
            continue
        if any(fnmatch.fnmatch(yol.name.lower(), k) for k in KAYNAK_GIZLI_DOSYA):
            if gizli_atlanan is not None:
                gizli_atlanan.append(goreli)
            continue
        if yol.name.endswith(KAYNAK_ATLA_UZANTI) and goreli.as_posix() != "gradle/wrapper/gradle-wrapper.jar":
            continue
        if yol.stat().st_size > 50 * 1024 * 1024:
            continue
        yield goreli


def kaynak_dizini_sorunu(ws):
    """Çalışma alanı bir mod projesine benzemiyorsa sebebini döner (ör. ev klasörünün herkese açık repoya gitmesini önler)."""
    ws = Path(ws).expanduser().resolve()
    if not ws.is_dir():
        return t(f"Klasör yok: {ws}", f"Folder not found: {ws}")
    ev = Path.home().resolve()
    if ws == ev or ws in ev.parents or ws == Path(ws.anchor):
        return t(f"{ws} ev klasörü ya da onun üstü; kaynak olarak yalnızca modun çalışma alanı verilebilir.",
                 f"{ws} is your home folder or above it; only the mod's workspace can be used as source.")
    gradle = any((ws / a).is_file() for a in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"))
    if not gradle or not (ws / "src").is_dir():
        return t(f"{ws} bir mod çalışma alanına benzemiyor (build.gradle ve src/ klasörü olmalı).",
                 f"{ws} does not look like a mod workspace (it needs build.gradle and a src/ folder).")
    return None


def kaynak_gizli_tara(kok, dosyalar):
    """Gizli bilgi içeren dosyalar: [(yol, satır, ne)]. Bulunan değerin kendisi hiçbir zaman döndürülmez."""
    bilinen = [d.encode() for d in anahtarlar.gizli_degerler()]
    bulunan = []
    for g in dosyalar:
        try:
            veri = (kok / g).read_bytes()
        except OSError:      # taranamayan dosya gönderilmez: durdur
            bulunan.append((g.as_posix(), 0, t("okunamadı, taranamadı", "unreadable, could not be scanned")))
            continue
        konum = next(((veri.find(d), t("kayıtlı API anahtarın", "one of your saved API keys")) for d in bilinen if d in veri), None)
        if veri[:2] in (b"\xff\xfe", b"\xfe\xff"):   # UTF-16 metin: kalıplar UTF-8 görünümünde aranır
            try:
                veri = veri.decode("utf-16").encode("utf-8")
            except UnicodeDecodeError:
                pass
            konum = konum or next(((veri.find(d), t("kayıtlı API anahtarın", "one of your saved API keys"))
                                   for d in bilinen if d in veri), None)
        if konum is None and len(veri) <= GIZLI_TARAMA_SINIRI:
            konum = next(((m.start(), ad) for ad, k in GIZLI_KALIPLAR if (m := k.search(veri))), None)
            if konum is None and g.name.lower().endswith(GIZLI_PAROLA_DOSYA) and (m := GIZLI_PAROLA.search(veri)):
                konum = (m.start(), t("parola ayarı", "password setting"))
        if konum:
            bulunan.append((g.as_posix(), veri.count(b"\n", 0, konum[0]) + 1, konum[1]))
    return bulunan


def kaynak_kontrol(kaynak):
    """Gönderilecek dosya listesi; çalışma alanı uygun değilse ya da içinde gizli bilgi varsa durur (prova'da da)."""
    sorun = kaynak_dizini_sorunu(kaynak)
    if sorun:
        hata(sorun)
    kaynak = Path(kaynak).expanduser().resolve()
    gizli_atlanan = []
    dosyalar = list(kaynak_dosyalari(kaynak, gizli_atlanan))
    if gizli_atlanan:
        print(t(f"  Kaynak: anahtar/kimlik dosyası olduğu için gönderilmeyecek: {', '.join(g.as_posix() for g in gizli_atlanan)}",
                f"  Source: not pushed because they are key/credential files: {', '.join(g.as_posix() for g in gizli_atlanan)}"))
    bulunan = kaynak_gizli_tara(kaynak, dosyalar)
    if bulunan:
        liste = "; ".join(f"{y}:{s} ({ne})" for y, s, ne in bulunan[:20])
        hata(t(f"Kaynak kodda gizli bilgi bulundu, HİÇBİR ŞEY gönderilmedi: {liste}. Bu bilgiyi dosyadan çıkar "
               f"(anahtarı ortam değişkeninden okut) ya da dosyayı --haric=yol/dosya ile hariç tut.",
               f"Secrets found in the source code, NOTHING was pushed: {liste}. Remove them from the file "
               f"(read the key from an environment variable) or exclude the file with --haric=path/file."))
    return kaynak, dosyalar


def gh_kaynak_yukle(repo, kaynak, surum, dal, prova, mesaj=None, on_kontrol=None):
    """Çalışma alanının kaynak kodunu repoya commit'leyip iter (release etiketi bu commit'e gider)."""
    import shutil
    kaynak, dosyalar = on_kontrol or kaynak_kontrol(kaynak)
    if not dosyalar:
        print(t(f"  UYARI: {kaynak} içinde yüklenecek kaynak dosyası bulunamadı.", f"  WARNING: no source files to upload in {kaynak}."))
        return
    toplam = sum((kaynak / g).stat().st_size for g in dosyalar)
    if toplam > KAYNAK_TOPLAM_SINIRI:
        boyut = {}
        for g in dosyalar:
            boyut[g.parts[0]] = boyut.get(g.parts[0], 0) + (kaynak / g).stat().st_size
        buyuk = ", ".join(f"{k} ({v // 2**20} MB)" for k, v in sorted(boyut.items(), key=lambda x: -x[1])[:3])
        return print(t(f"  UYARI: kaynak {toplam // 2**20} MB, çok büyük; yüklenmedi. En büyükler: {buyuk}. --haric=klasor ile hariç tutabilirsin.",
                       f"  WARNING: source is {toplam // 2**20} MB, too large; not uploaded. Largest: {buyuk}. Use --haric=folder to exclude."))
    if prova:
        print(t(f"  (prova) GitHub: {kaynak} içindeki {len(dosyalar)} kaynak dosyası {repo} reposuna gönderilecek (gizli bilgi taraması temiz).",
                f"  (dry run) GitHub: {len(dosyalar)} source files from {kaynak} would be pushed to {repo} (secret scan clean)."))
        return
    gecici = Path(tempfile.mkdtemp(prefix="modyukle-kaynak-"))
    try:
        klon = gecici / "repo"
        r = gh("repo", "clone", repo, str(klon), "--", "--depth", "1")
        if r.returncode != 0:
            return print(t(f"  UYARI: repo klonlanamadı, kaynak kod yüklenmedi: {r.stderr.strip()}",
                           f"  WARNING: could not clone the repo, source not uploaded: {r.stderr.strip()}"))
        for g in dosyalar:
            hedef = klon / g
            hedef.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kaynak / g, hedef)
        login = gh("api", "user", "-q", ".login").stdout.strip() or "modyukle"
        git = ["git", "-C", str(klon), "-c", f"user.name={login}", "-c", f"user.email={login}@users.noreply.github.com",
               "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
        ortam = alt_ortam()
        subprocess.run([*git, "add", "-A"], capture_output=True, text=True, env=ortam)
        if not subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True, env=ortam).stdout.strip():
            return print(t("  GitHub: kaynak kod zaten güncel.", "  GitHub: source code already up to date."))
        c = subprocess.run([*git, "commit", "-m", mesaj or f"Source for v{surum}"], capture_output=True, text=True, env=ortam)
        if c.returncode != 0:
            return print(t(f"  UYARI: commit başarısız: {c.stderr.strip() or c.stdout.strip()}", f"  WARNING: commit failed: {c.stderr.strip() or c.stdout.strip()}"))
        pu = subprocess.run([*git, "push", "origin", f"HEAD:{dal}"], capture_output=True, text=True, env=ortam)
        if pu.returncode != 0:
            return print(t(f"  UYARI: push başarısız, kaynak kod yüklenmedi: {pu.stderr.strip()}", f"  WARNING: push failed, source not uploaded: {pu.stderr.strip()}"))
        print(t(f"  GitHub: {len(dosyalar)} kaynak dosyası {repo}/{dal} dalına gönderildi.", f"  GitHub: pushed {len(dosyalar)} source files to {repo}/{dal}."))
    finally:
        shutil.rmtree(gecici, ignore_errors=True)


def aciklama_oku(proje):
    """aciklamalar/<proje>.txt -> (kısa açıklama, Markdown gövde); dosya yoksa (None, None)."""
    yol = DIZIN.parent / "aciklamalar" / f"{proje}.txt"
    if not yol.exists():
        return None, None
    ust, _, govde = yol.read_text("utf-8").partition("\n---\n")
    return ust.replace("Short description:", "").strip(), govde.strip()


README_ISARETI = "<!-- generated by modyukle -->"


def gh_sayfa(repo, proje, bilgi, dal, prova, zorla=False):
    """GitHub reposunun açıklamasını ve README.md'sini aciklamalar/<proje>.txt'ten yazar.
    README yalnızca yoksa, boş taslaksa (--add-readme) ya da modyukle üretmişse üzerine yazılır; zorla=True her durumda."""
    import base64
    kisa, govde = aciklama_oku(proje)
    if not govde:
        return print(t(f"  GitHub: aciklamalar/{proje}.txt yok, sayfa açıklaması yazılmadı.", f"  GitHub: aciklamalar/{proje}.txt not found, page description not written."))
    govde = re.sub(r"\A# .*\n+", "", govde)  # başlığı biz koyuyoruz
    rozetler = (f"![Minecraft](https://img.shields.io/badge/Minecraft-{bilgi['mc']}-62b47a) "
                f"![{bilgi['yukleyici']}](https://img.shields.io/badge/loader-{bilgi['yukleyici']}-e68c37) "
                f"![Release](https://img.shields.io/github/v/release/{repo})")
    readme = f"{README_ISARETI}\n# {bilgi['ad']}\n\n" + (f"> {kisa}\n\n" if kisa else "") + f"{rozetler}\n\n{govde}\n"
    mevcut = gh("api", f"repos/{repo}/contents/README.md?ref={dal}")
    sha, eski = None, ""
    if mevcut.returncode == 0:
        j = json.loads(mevcut.stdout)
        sha, eski = j["sha"], base64.b64decode(j["content"]).decode("utf-8", "replace")
    taslak = len(eski.strip()) < 200 and "\n## " not in eski
    if sha and not (zorla or taslak or README_ISARETI in eski):
        print(t("  GitHub: README elle düzenlenmiş görünüyor, dokunulmadı (zorlamak için: modyukle readme <proje> --evet).",
                "  GitHub: README looks hand-edited, left untouched (force with: modyukle readme <project> --evet)."))
    elif prova:
        print(t(f"  (prova) GitHub: {repo} README.md ve açıklaması aciklamalar/{proje}.txt'ten yazılacak.",
                f"  (dry run) GitHub: README.md and description of {repo} would be written from aciklamalar/{proje}.txt."))
        return
    else:
        args = ["api", "-X", "PUT", f"repos/{repo}/contents/README.md", "-f", "message=Update README",
                "-f", "content=" + base64.b64encode(readme.encode()).decode(), "-f", f"branch={dal}"]
        if sha:
            args += ["-f", f"sha={sha}"]
        r = gh(*args)
        print(t("  GitHub: README.md yazıldı.", "  GitHub: README.md written.") if r.returncode == 0
              else t(f"  UYARI: README yazılamadı: {r.stderr.strip()}", f"  WARNING: could not write README: {r.stderr.strip()}"))
    if kisa and not prova:
        r = gh("repo", "edit", repo, "--description", kisa[:350])
        if r.returncode != 0:
            print(t(f"  UYARI: repo açıklaması yazılamadı: {r.stderr.strip()}", f"  WARNING: could not set repo description: {r.stderr.strip()}"))


def gh_proje_hazirla(slug, bilgi, ayar, prova=False):
    if ayar.get("github_repo"):
        print(t(f"  GitHub: repo zaten kayıtlı ({ayar['github_repo']}), yenisi oluşturulmayacak.", f"  GitHub: repo already registered ({ayar['github_repo']}), not creating a new one."))
        return ayar["github_repo"]
    r = gh("api", "user", "-q", ".login")
    if r.returncode != 0:
        hata(t("gh ile giriş yapılmamış: gh auth login", "Not logged in with gh: run gh auth login"))
    repo = f"{r.stdout.strip()}/{slug}"
    if gh("repo", "view", repo).returncode == 0:
        print(t(f"  GitHub: {repo} zaten var, yenisi oluşturulmayacak.", f"  GitHub: {repo} already exists, not creating a new one."))
        return repo
    if prova:
        print(t(f"  (prova) GitHub: {repo} yok, gerçek çalıştırmada oluşturulacak.", f"  (dry run) GitHub: {repo} does not exist; it will be created on a real run."))
        return ""
    print(t(f"  GitHub: {repo} yok, oluşturuluyor...", f"  GitHub: {repo} does not exist, creating..."))
    r = gh("repo", "create", repo, "--public", "--add-readme",
           "--description", f"{bilgi['ad']} - Minecraft {bilgi['yukleyici']} mod")
    if r.returncode != 0:
        hata(t(f"GitHub reposu oluşturulamadı: {r.stderr}", f"Could not create the GitHub repo: {r.stderr}"))
    print(t(f"  Oluşturuldu: https://github.com/{repo}", f"  Created: https://github.com/{repo}"))
    return repo


# ---------- Nexus Mods (v3 API) ----------
NX_RESMI = "https://api.nexusmods.com/v3"
NX_TEK_PARCA_SINIRI = 100 * 1024 * 1024   # bundan büyük dosyalar çok parçalı yükleme ister (desteklenmiyor)


def nx_taban():
    """Resmî Nexus API'si; NEXUS_API_BASE yalnızca yerel test sunucusu olabilir (anahtar başka yere gitmesin)."""
    taban = os.environ.get("NEXUS_API_BASE", "").strip().rstrip("/")
    if not taban or taban == NX_RESMI:
        return NX_RESMI
    u = urllib.parse.urlsplit(taban)
    if u.scheme in ("http", "https") and u.hostname in ("127.0.0.1", "localhost", "::1"):
        return taban
    hata(t(f"NEXUS_API_BASE yalnızca yerel bir test sunucusu (127.0.0.1 / localhost) olabilir: {taban!r}",
           f"NEXUS_API_BASE may only point to a local test server (127.0.0.1 / localhost): {taban!r}"))


def nx_istek(yol, yontem="GET", veri=None):
    h = {"User-Agent": UA, "Accept": "application/json"}
    govde = None
    if veri is not None:
        govde = json.dumps(veri).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(nx_taban() + yol, data=govde, method=yontem, headers=h)
    # "unredirected": urllib does not copy it to a redirect target (another host / plain http)
    req.add_unredirected_header("apikey", anahtar("NEXUS_TOKEN"))
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            ham = r.read()
            return r.status, (json.loads(ham) if ham else None)
    except urllib.error.HTTPError as e:
        ham = e.read()
        try:
            return e.code, json.loads(ham)
        except Exception:
            return e.code, {"error": ham.decode("utf-8", "ignore")[:500]}


def nx_veri(kod, cevap, ne):
    if kod not in (200, 201):
        hata(t(f"Nexus: {ne} başarısız ({kod}): {json.dumps(cevap, ensure_ascii=False)[:500]}",
               f"Nexus: {ne} failed ({kod}): {json.dumps(cevap, ensure_ascii=False)[:500]}"))
    return (cevap or {}).get("data", cevap)


def nx_temiz_ad(ad):
    return re.sub(r"[^a-zA-Z0-9 _'().-]", "", ad).strip()[:50] or "Mod"


def nx_temiz_surum(v):
    return re.sub(r"[^a-zA-Z0-9.-]", "-", v)[:50]


def nx_adres_sor(ayar):
    """Mod sayfası adresini sorar ve ayar'a yazar. Boş bırakılırsa False."""
    print(t("  Nexus'ta mod sayfasını sitede oluştur (API sayfa açamaz), sonra adresini gir.",
            "  Create the mod page on Nexus first (the API cannot create pages), then enter its address."))
    giris = sor(t("  Nexus mod sayfası adresi, örn. nexusmods.com/minecraft/mods/123 (boş = Nexus'u atla)",
                  "  Nexus mod page address, e.g. nexusmods.com/minecraft/mods/123 (empty = skip Nexus)"))
    if not giris:
        print(t("  Nexus atlandı.", "  Nexus skipped."))
        return False
    m = re.search(r"nexusmods\.com/([a-z0-9_-]+)/mods/(\d+)", giris)
    if m:
        ayar["nexus_oyun"], ayar["nexus_mod"] = m.group(1), m.group(2)
    elif giris.isdigit():
        ayar["nexus_oyun"], ayar["nexus_mod"] = ayar.get("nexus_oyun", "minecraft"), giris
    else:
        hata(t("Nexus adresi anlaşılamadı. Örnek: https://www.nexusmods.com/minecraft/mods/123",
               "Could not understand the Nexus address. Example: https://www.nexusmods.com/minecraft/mods/123"))
    return True


def nx_hazirla(ayar, tum):
    """Mod sayfasını (oyun + numara) çözer, yüklenecek dosyayı (file id) belirler. None = Nexus'u atla."""
    if not anahtar("NEXUS_TOKEN"):
        if tum:
            print(t("  Nexus: NEXUS_TOKEN tanımlı değil, atlanıyor.", "  Nexus: NEXUS_TOKEN is not set, skipping."))
            return None
        hata(t("NEXUS_TOKEN tanımlı değil (https://www.nexusmods.com/settings/api-keys)",
               "NEXUS_TOKEN is not set (https://www.nexusmods.com/settings/api-keys)"))
    if not ayar.get("nexus_mod"):
        if not nx_adres_sor(ayar):
            return None
        ayar_dogrula(ayar)   # cevap anahtarlı Nexus adresine girmeden önce
    oyun = ayar.setdefault("nexus_oyun", "minecraft")
    kod, c = nx_istek(f"/games/{oyun}/mods/{ayar['nexus_mod']}")
    mod_uid = str(nx_veri(kod, c, t("mod sayfası sorgusu", "mod page lookup")).get("id", ""))
    if not mod_uid:
        hata(t("Nexus: mod kimliği alınamadı.", "Nexus: could not get the mod ID."))
    dosya_id = ayar.get("nexus_file_id", "")
    if not dosya_id:
        kod, c = nx_istek(f"/mods/{mod_uid}/files")
        dosyalar = nx_veri(kod, c, t("dosya listesi", "file list")).get("mod_files", [])
        if len(dosyalar) == 1:
            dosya_id = str(dosyalar[0]["id"])
            print(t(f"  Nexus: sayfadaki tek dosya seçildi: {dosyalar[0].get('name')} ({dosya_id})",
                    f"  Nexus: the only file on the page was selected: {dosyalar[0].get('name')} ({dosya_id})"))
        elif len(dosyalar) > 1:
            liste = "; ".join(f"{i + 1}) {d.get('name')}" for i, d in enumerate(dosyalar))
            sec = sor(t(f"  Nexus'ta birden çok dosya var: {liste}. Hangisine yeni sürüm yüklensin? (numara)",
                        f"  Several files on Nexus: {liste}. Which one gets the new version? (number)"), "1")
            if not re.fullmatch(r"[0-9]{1,4}", sec.strip()) or not 1 <= int(sec) <= len(dosyalar):
                hata(t("Geçersiz seçim.", "Invalid choice."))
            dosya_id = str(dosyalar[int(sec) - 1]["id"])
        else:
            print(t("  Nexus: sayfada henüz dosya yok, ilk dosya oluşturulacak.",
                    "  Nexus: the page has no files yet, the first file will be created."))
    ayar["nexus_file_id"] = dosya_id
    return {"oyun": oyun, "mod_uid": mod_uid, "dosya_id": dosya_id}


def nx_yukle(plan, jar, bilgi, changelog_metni, ayar, prova):
    """Yüklenirse True, atlanırsa False döner."""
    surum = nx_temiz_surum(bilgi["surum"])
    dosya_id = plan["dosya_id"]
    if dosya_id:
        kod, c = nx_istek(f"/mod-files/{dosya_id}/versions")
        if kod == 200 and any(v.get("version") == surum for v in (nx_veri(kod, c, "versions") or {}).get("versions", [])):
            print(t(f"  Nexus: {surum} zaten yüklü, atlanıyor.", f"  Nexus: {surum} already uploaded, skipping."))
            return False
    boyut = jar.stat().st_size
    if boyut > NX_TEK_PARCA_SINIRI:
        hata(t(f"Nexus: dosya {boyut // 1048576} MiB; 100 MiB üstü çok parçalı yükleme gerekir, bu araç henüz desteklemiyor.",
               f"Nexus: the file is {boyut // 1048576} MiB; files over 100 MiB need multipart upload, which this tool does not support yet."))
    ad = nx_temiz_ad(ayar.get("nexus_dosya_adi") or bilgi["ad"])
    kategori = ayar.get("nexus_kategori", "main")
    aciklama = (changelog_metni.strip().splitlines() or [""])[0][:255]
    if prova:
        islem = t("yeni sürüm", "new version") if dosya_id else t("ilk dosya", "first file")
        print(t(f"  (prova) Nexus: '{ad}' {surum} ({islem}, kategori {kategori}) yüklenecek; oyun {plan['oyun']}, mod {ayar['nexus_mod']}.",
                f"  (dry run) Nexus: would upload '{ad}' {surum} ({islem}, category {kategori}); game {plan['oyun']}, mod {ayar['nexus_mod']}."))
        return True
    veri = jar.read_bytes()
    md5 = hashlib.md5(veri)
    print(t(f"  Nexus: yükleniyor ({boyut // 1024} KiB)...", f"  Nexus: uploading ({boyut // 1024} KiB)..."))
    kod, c = nx_istek("/uploads", "POST", {"size_bytes": boyut, "filename": jar.name, "md5": md5.hexdigest()})
    yukleme = nx_veri(kod, c, t("yükleme oturumu", "upload session"))
    put = urllib.request.Request(yukleme["presigned_url"], data=veri, method="PUT", headers={
        "Content-Disposition": f'attachment; filename="{jar.name}"',
        "Content-MD5": base64.b64encode(md5.digest()).decode(), "Content-Type": "application/octet-stream"})
    try:
        urllib.request.urlopen(put, timeout=600).read()
    except urllib.error.HTTPError as e:
        hata(t(f"Nexus: dosya gönderilemedi ({e.code}): {e.read().decode('utf-8', 'ignore')[:300]}",
               f"Nexus: could not send the file ({e.code}): {e.read().decode('utf-8', 'ignore')[:300]}"))
    kod, c = nx_istek(f"/uploads/{yukleme['id']}/finalise", "POST")
    nx_veri(kod, c, t("yüklemeyi kapatma", "finalise"))
    for _ in range(60):
        kod, c = nx_istek(f"/uploads/{yukleme['id']}")
        if nx_veri(kod, c, t("yükleme durumu", "upload status")).get("state") == "available":
            break
        time.sleep(2)
    else:
        hata(t("Nexus: yükleme 2 dakikada hazır olmadı.", "Nexus: the upload was not ready after 2 minutes."))
    govde = {"upload_id": yukleme["id"], "name": ad, "version": surum, "file_category": kategori}
    if aciklama:
        govde["description"] = aciklama
    govde["update_mod_version"] = ayar.get("nexus_surum_guncelle", "true") == "true"
    if dosya_id:
        govde["archive_existing_file"] = ayar.get("nexus_eskiyi_arsivle", "false") == "true"
        kod, c = nx_istek(f"/mod-files/{dosya_id}/versions", "POST", govde)
        sonuc = nx_veri(kod, c, t("sürüm oluşturma", "version creation"))
    else:
        govde["mod_id"] = plan["mod_uid"]
        if kategori == "main":
            govde["primary_mod_manager_download"] = True
        kod, c = nx_istek("/mod-files", "POST", govde)
        sonuc = nx_veri(kod, c, t("dosya oluşturma", "file creation"))
        ayar["nexus_file_id"] = str((sonuc.get("file") or sonuc).get("id", ""))
    print(t(f"  Nexus: {surum} yüklendi.", f"  Nexus: {surum} uploaded."))
    if changelog_metni.strip():
        kod, c = nx_istek(f"/mods/{plan['mod_uid']}/changelogs", "POST",
                          {"version": surum, "changelog": changelog_metni.strip()[:65535]})
        if kod in (200, 201):
            print(t("  Nexus: değişiklik notu eklendi.", "  Nexus: changelog added."))
        else:
            print(t(f"  UYARI: Nexus değişiklik notu eklenemedi ({kod}): {json.dumps(c, ensure_ascii=False)[:300]}",
                    f"  WARNING: could not add the Nexus changelog ({kod}): {json.dumps(c, ensure_ascii=False)[:300]}"))
    return True



def nexus_sayfa(proje, kabul_edildi, prova):
    """aciklamalar/<proje>.txt (Markdown) → Nexus BBCode; mod sayfasının kısa ve tam açıklamasını günceller."""
    from nexus_bbcode import md_bbcode
    if not anahtar("NEXUS_TOKEN"):
        hata(t("NEXUS_TOKEN tanımlı değil (https://www.nexusmods.com/settings/api-keys)",
               "NEXUS_TOKEN is not set (https://www.nexusmods.com/settings/api-keys)"))
    dosya = DIZIN.parent / "aciklamalar" / f"{proje}.txt"
    if not dosya.exists():
        hata(t(f"Açıklama dosyası yok: {dosya}", f"Description file not found: {dosya}"))
    ust, _, govde = dosya.read_text("utf-8").partition("\n---\n")
    kisa = re.sub(r"\s+", " ", ust.replace("Short description:", "")).strip()
    bb = md_bbcode(govde.strip())
    if not kisa or not bb:
        hata(t("Açıklama dosyasında kısa açıklama ya da gövde boş.", "The short description or body in the description file is empty."))
    mod_dizini = DIZIN / "modlar" / proje
    ayar_yolu = mod_dizini / "ayarlar.properties"
    ayar = ayar_oku(ayar_yolu)
    ayar_dogrula(ayar, proje)
    if not ayar.get("nexus_mod"):
        if not nx_adres_sor(ayar):
            return
        ayar_dogrula(ayar, proje)
        if not prova:
            mod_dizini.mkdir(parents=True, exist_ok=True)
            if not ayar_yolu.exists():
                ayar_yolu.write_text("# modyukle tarafından oluşturuldu.\n", "utf-8")
            ayar_yaz(ayar_yolu, ayar)
    oyun = ayar.get("nexus_oyun", "minecraft")
    kod, c = nx_istek(f"/games/{oyun}/mods/{ayar['nexus_mod']}")
    mod_uid = str(nx_veri(kod, c, t("mod sayfası sorgusu", "mod page lookup")).get("id", ""))
    if not mod_uid:
        hata(t("Nexus: mod kimliği alınamadı.", "Nexus: could not get the mod ID."))
    print(t(f"=== Nexus sayfası: {oyun}/mods/{ayar['nexus_mod']} ← aciklamalar/{proje}.txt",
            f"=== Nexus page: {oyun}/mods/{ayar['nexus_mod']} ← aciklamalar/{proje}.txt"))
    print(t("  Kısa açıklama:", "  Short description:"), kisa)
    print(t("  Tam açıklama (BBCode):", "  Full description (BBCode):"))
    for satir in bb.splitlines():
        print("    " + satir)
    if prova:
        print(t("  (prova) Gönderilmedi.", "  (dry run) Not sent."))
        return
    if not kabul_edildi and not evet(sor(t("  Bu metin Nexus sayfasına gönderilsin mi? (e/h)", "  Send this text to the Nexus page? (y/n)"), t("h", "n"))):
        print(t("  Gönderilmedi.", "  Not sent."))
        return
    kod, c = nx_istek(f"/mods/{mod_uid}", "PATCH", {"summary": kisa, "description": bb})
    if kod not in (200, 204):
        hata(t(f"Nexus: sayfa güncellenemedi ({kod}): {json.dumps(c, ensure_ascii=False)[:500]}",
               f"Nexus: could not update the page ({kod}): {json.dumps(c, ensure_ascii=False)[:500]}"))
    print(t("  Nexus: sayfa açıklaması güncellendi.", "  Nexus: page description updated."))


def anahtar_komutu(argv, sil):
    """modyukle anahtar [AD] [--sil]: anahtar argv'ye hiç yazılmaz, gizli girişle (getpass) alınır."""
    import getpass
    if not argv:
        kasa = anahtarlar.kasa_adi()
        print(t(f"Anahtar kasası: {kasa}" if kasa else f"Anahtar kasası yok; ŞİFRESİZ dosya: {anahtarlar.dosya_yolu()}",
                f"Key store: {kasa}" if kasa else f"No keyring; NOT encrypted file: {anahtarlar.dosya_yolu()}"))
        for ad in anahtarlar.TOKENLAR:
            deger, yer = anahtarlar.oku(ad), anahtarlar.nerede(ad)
            print(f"  {ad}: " + (f"…{deger[-4:]} ({yer})" if len(deger) > 8 else (yer or t("girilmedi", "not set"))))
        return
    ad = argv[0].upper()
    if ad not in anahtarlar.TOKENLAR or len(argv) > 1:
        hata(t(f"Kullanım: modyukle anahtar [{'|'.join(anahtarlar.TOKENLAR)}] [--sil]",
               f"Usage: modyukle anahtar [{'|'.join(anahtarlar.TOKENLAR)}] [--sil]"))
    if sil:
        anahtarlar.yaz(ad, "")
        return print(t(f"{ad} silindi.", f"{ad} deleted."))
    deger = getpass.getpass(t(f"{ad} (yazdığın görünmez): ", f"{ad} (input is hidden): ")).strip()
    if not deger:
        hata(t("Boş anahtar; hiçbir şey değişmedi.", "Empty key; nothing changed."))
    anahtarlar.yaz(ad, deger)
    print(t(f"{ad} kaydedildi ({anahtarlar.nerede(ad)}).", f"{ad} saved ({anahtarlar.nerede(ad)})."))


def _main():
    sys.stdout.reconfigure(line_buffering=True)
    bayraklar = {"--prova", "--incele", "--evet"}
    kaynak_dizin = next((Path(a.split("=", 1)[1]).expanduser() for a in sys.argv[1:] if a.startswith("--kaynak=")), None)
    yukleme_adi = next((a.split("=", 1)[1].strip() for a in sys.argv[1:] if a.startswith("--dosya-adi=")), "")
    if kaynak_dizin and (sorun := kaynak_dizini_sorunu(kaynak_dizin)):
        hata(sorun)
    KAYNAK_HARIC.update(x.strip().replace("\\", "/").strip("/") for a in sys.argv[1:] if a.startswith("--haric=")
                        for x in a.split("=", 1)[1].split(",") if x.strip().strip("/\\"))
    etiket = next((a.split("=", 1)[1].strip() for a in sys.argv[1:] if a.startswith("--etiket=")), "")
    surum_zorla = next((a.split("=", 1)[1].strip() for a in sys.argv[1:] if a.startswith("--surum=")), "")
    if surum_zorla and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}", surum_zorla):
        hata(t(f"Geçersiz sürüm: {surum_zorla!r}", f"Invalid version: {surum_zorla!r}"))
    if etiket and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", etiket):
        hata(t(f"Geçersiz etiket: {etiket!r} (harf, rakam, . _ - / kullan)", f"Invalid tag: {etiket!r} (use letters, digits, . _ - /)"))
    argv = [a for a in sys.argv[1:] if a not in bayraklar | {"--sil"} and not a.startswith(("--kaynak=", "--dosya-adi=", "--haric=", "--etiket=", "--surum="))]
    if argv[:1] == ["anahtar"]:
        return anahtar_komutu(argv[1:], "--sil" in sys.argv[1:])
    if argv[:1] == ["kaynak"]:
        if len(argv) != 3:
            hata(t("Kullanım: modyukle kaynak <proje> <çalışma alanı> [--prova]", "Usage: modyukle kaynak <project> <workspace> [--prova]"))
        proje = re.sub(r"[^a-z0-9_]+", "_", argv[1].lower().replace("-", "_")).strip("_")
        ayar = ayar_oku(DIZIN / "modlar" / proje / "ayarlar.properties")
        ayar_dogrula(ayar, proje)
        if not ayar.get("github_repo"):
            hata(t(f"{proje} için kayıtlı GitHub reposu yok.", f"No GitHub repo registered for {proje}."))
        ws = Path(argv[2]).expanduser().resolve()
        return gh_kaynak_yukle(ayar["github_repo"], ws, "?", ayar.get("github_dal", "main"), "--prova" in sys.argv[1:], mesaj="Update source code")
    if argv[:1] == ["readme"]:
        if len(argv) != 2:
            hata(t("Kullanım: modyukle readme <proje> [--prova] [--evet]", "Usage: modyukle readme <project> [--prova] [--evet]"))
        proje = re.sub(r"[^a-z0-9_]+", "_", argv[1].lower().replace("-", "_")).strip("_")
        ayar = ayar_oku(DIZIN / "modlar" / proje / "ayarlar.properties")
        ayar_dogrula(ayar, proje)
        if not ayar.get("github_repo"):
            hata(t(f"{proje} için kayıtlı GitHub reposu yok.", f"No GitHub repo registered for {proje}."))
        bilgi = {"ad": proje.replace("_", " ").title(), "mc": ayar.get("mc_surumu", "26.1.2"), "yukleyici": "NeoForge"}
        ad_dosya = DIZIN.parent / "aciklamalar" / f"{proje}.txt"
        if ad_dosya.exists():
            m = re.search(r"^# (.+)$", ad_dosya.read_text("utf-8"), re.M)
            if m:
                bilgi["ad"] = m.group(1).strip()
        return gh_sayfa(ayar["github_repo"], proje, bilgi, ayar.get("github_dal", "main"), "--prova" in sys.argv[1:], zorla="--evet" in sys.argv[1:])
    if argv[:1] == ["sayfa"]:
        if len(argv) != 2:
            hata(t("Kullanım: modyukle sayfa <proje> [--prova] [--evet]", "Usage: modyukle sayfa <project> [--prova] [--evet]"))
        proje = re.sub(r"[^a-z0-9_]+", "_", argv[1].lower().replace("-", "_")).strip("_")
        return nexus_sayfa(proje, "--evet" in sys.argv[1:], "--prova" in sys.argv[1:])
    prova = "--prova" in sys.argv[1:]
    incele = "--incele" in sys.argv[1:]
    if len(argv) != 3:
        print(__doc__)
        mevcut = sorted(p.name for p in (DIZIN / "modlar").iterdir() if p.is_dir() and p.name != "ornek")
        print(t("Kayıtlı projeler:", "Registered projects:"), ", ".join(mevcut) or t("yok", "none"))
        sys.exit(1)
    platform_arg, proje_arg, jar_arg = argv
    platformlar = PLATFORMLAR if platform_arg == "hepsi" else [p.strip() for p in platform_arg.lower().split(",")]
    for p in platformlar:
        if p not in PLATFORMLAR:
            hata(t(f"Bilinmeyen platform: {p}  (modrinth, github, curseforge, nexus, hepsi)", f"Unknown platform: {p}  (modrinth, github, curseforge, nexus, hepsi)"))
    jar = Path(jar_arg).expanduser().resolve()
    if not jar.is_file():
        hata(t(f"Dosya yok: {jar}", f"File not found: {jar}"))

    proje = re.sub(r"[^a-z0-9_]+", "_", proje_arg.lower().replace("-", "_")).strip("_")
    slug = proje.replace("_", "-")
    bilgi = jar_bilgisi(jar)
    if surum_zorla and surum_zorla != bilgi["surum"]:
        print(t(f"  Sürüm elle verildi: {surum_zorla} (jar'da {bilgi['surum']} yazıyor)",
                f"  Version overridden: {surum_zorla} (the jar says {bilgi['surum']})"))
        bilgi["surum"] = surum_zorla
    if yukleme_adi:
        import shutil
        yukleme_adi = Path(yukleme_adi).name
        if not yukleme_adi.lower().endswith(".jar"):
            yukleme_adi += ".jar"
        if yukleme_adi != jar.name:
            klasor = Path(tempfile.mkdtemp(prefix="modyukle-ad-"))
            GECICI_DIZINLER.append(klasor)
            shutil.copy2(jar, klasor / yukleme_adi)
            jar = klasor / yukleme_adi
            print(t(f"  Yüklenecek dosya adı: {yukleme_adi}", f"  Upload file name: {yukleme_adi}"))
    print(f"=== {bilgi['ad']} {bilgi['surum']} | {bilgi['yukleyici']} {bilgi['mc']} | proje: {proje}")
    if bilgi["modid"] != proje:
        print(t(f"  Not: jar'daki modId '{bilgi['modid']}', proje adı '{proje}'.", f"  Note: modId in the jar is '{bilgi['modid']}', project name is '{proje}'."))

    mod_dizini = DIZIN / "modlar" / proje
    ayar_yolu = mod_dizini / "ayarlar.properties"
    ayar_dosyasi_dogrula(ayar_yolu)
    ayar = ayar_oku(ayar_yolu)
    ayar_dogrula(ayar, proje)
    kaynak_on_kontrol = None
    if kaynak_dizin and "github" in platformlar:   # web'e bir şey gitmeden önce: klasör uygun mu, gizli bilgi var mı
        kaynak_on_kontrol = kaynak_kontrol(kaynak_dizin)

    gorevler = []
    mr_id = ""
    if "modrinth" in platformlar:
        mr_id = mr_proje_hazirla(proje, slug, bilgi, ayar, prova)
        if mr_id:
            ayar["modrinth_id"] = mr_id
            ayar.setdefault("ortam", "server_only" if bilgi["sadece_sunucu"] else "client_and_server")
            if "gerekli" not in ayar:
                ayar["gerekli"] = ",".join(mr_bagimliliklari_dogrula(bilgi["gerekli"]))
                ayar["istege_bagli"] = ",".join(mr_bagimliliklari_dogrula(bilgi["istege"]))
            if mr_surum_var_mi(mr_id, bilgi["surum"]):
                print(t(f"  Modrinth: {bilgi['surum']} zaten yüklü, atlanıyor.", f"  Modrinth: {bilgi['surum']} already uploaded, skipping."))
            else:
                gorevler.append("publishModrinth")
    if "github" in platformlar:
        repo = gh_proje_hazirla(slug, bilgi, ayar, prova)
        if repo:
            ayar["github_repo"] = repo
            ayar.setdefault("github_dal", "main")
            gh_sayfa(repo, proje, bilgi, ayar["github_dal"], prova)
            etiket_adi = etiket or f"v{bilgi['surum']}"
            if gh("release", "view", etiket_adi, "-R", repo).returncode == 0:
                print(t(f"  GitHub: {etiket_adi} zaten yüklü, atlanıyor.", f"  GitHub: {etiket_adi} already uploaded, skipping."))
            else:
                if kaynak_dizin:
                    gh_kaynak_yukle(repo, kaynak_dizin, bilgi["surum"], ayar["github_dal"], prova, on_kontrol=kaynak_on_kontrol)
                if not prova and not anahtarlar.gh_token():
                    hata(t("GitHub'a giriş yapılmamış (gh auth login) ve GITHUB_TOKEN yok.",
                           "Not logged in to GitHub (gh auth login) and no GITHUB_TOKEN."))
                gorevler.append("publishGithub")
    if "curseforge" in platformlar:
        if not anahtar("CURSEFORGE_TOKEN"):
            hata(t("CURSEFORGE_TOKEN tanımlı değil", "CURSEFORGE_TOKEN is not set"))
        if not ayar.get("curseforge_id"):
            print(t("  CurseForge'da proje API ile oluşturulamaz. Sitede oluştur (curseforge.com → Create Project),",
                    "  CurseForge projects cannot be created via the API. Create it on the site (curseforge.com → Create Project),"))
            cf = sor(t("  sonra Project ID'yi gir (boş = CurseForge'u atla)", "  then enter the Project ID (empty = skip CurseForge)"))
            if cf:
                ayar["curseforge_id"] = cf
                ayar["gerekli_curseforge"] = sor(t("  CurseForge'daki gerekli bağımlılık slug'ları, virgülle", "  Required dependency slugs on CurseForge, comma-separated"),
                                                 ",".join(bilgi["gerekli"]))
                ayar_dogrula(ayar, proje)   # cevaplar hemen denetlenir
        else:
            print(t(f"  CurseForge: proje zaten kayıtlı ({ayar['curseforge_id']}), yenisi oluşturulmayacak.", f"  CurseForge: project already registered ({ayar['curseforge_id']}), not creating a new one."))
        if ayar.get("curseforge_id"):
            gorevler.append("publishCurseforge")
        else:
            print(t("  CurseForge atlandı.", "  CurseForge skipped."))

    nexus_plani = None
    if "nexus" in platformlar:
        nexus_plani = nx_hazirla(ayar, platform_arg == "hepsi")

    ayar_dogrula(ayar, proje)   # sorulara verilen cevaplar dahil
    if not prova or ayar_yolu.exists():
        mod_dizini.mkdir(parents=True, exist_ok=True)
        if not ayar_yolu.exists():
            ayar_yolu.write_text("# modyukle tarafından oluşturuldu. Boş bırakılan platforma yüklenmez.\n", "utf-8")
        ayar_yaz(ayar_yolu, ayar)
    changelog = mod_dizini / "changelog.txt"

    def changelog_metni():
        return changelog.read_text("utf-8") if changelog.exists() else ""

    def nexus_calistir():
        if not nexus_plani:
            return False
        yapildi = nx_yukle(nexus_plani, jar, bilgi, changelog_metni(), ayar, prova)
        if yapildi and not prova:
            ayar_yaz(ayar_yolu, ayar)   # yeni file id kaydedilsin
        return yapildi

    def changelog_arsivle():
        if changelog.exists() and changelog.read_text("utf-8").strip():
            arsiv = mod_dizini / f"changelog-{bilgi['surum']}.txt"
            changelog.rename(arsiv)
            changelog.write_text("", "utf-8")
            print(t(f"  Değişiklik notu {arsiv.name} olarak arşivlendi, changelog.txt bir sonraki sürüm için boşaltıldı.", f"  Changelog archived as {arsiv.name}; changelog.txt emptied for the next version."))

    if not gorevler:
        if nexus_calistir():
            if not prova:
                changelog_arsivle()
        else:
            print(t("Yüklenecek yeni sürüm yok.", "No new version to upload."))
        if mr_id and not prova:
            mr_ortam_ayarla(mr_id, bilgi["surum"], ayar["ortam"])
            mr_incelemeye_gonder(mr_id, incele)
        return

    if not changelog.exists() or not changelog.read_text("utf-8").strip():
        print(t(f"  Not: {changelog} boş, değişiklik notu olarak '{bilgi['ad']} {bilgi['surum']}' yazılacak.", f"  Note: {changelog} is empty, '{bilgi['ad']} {bilgi['surum']}' will be used as the changelog."))

    ayar_dosyasi_dogrula(ayar_yolu)   # build.gradle bu dosyayı Java ile okuyacak
    # Gradle görev girdilerini (accessToken dahil) proje önbelleğine düz metin yazar: her çalıştırmada geçici,
    # yalnızca sahibinin okuyabildiği bir önbellek kullanılır ve sonunda silinir (adında PID var: süreç
    # öldürülürse bir sonraki çalıştırma siler). Daemon da kalıcı olmasın.
    gradle_onbellek = Path(tempfile.mkdtemp(prefix=f"modyukle-gradle-{os.getpid()}-", dir=gecici_kok()))
    GECICI_DIZINLER.append(gradle_onbellek)
    gradlew = DIZIN / ("gradlew.bat" if os.name == "nt" else "gradlew")
    komut = [str(gradlew), "-p", str(DIZIN), "--console=plain", "--no-daemon", "--project-cache-dir", str(gradle_onbellek), *gorevler,
             f"-Pmod={proje}", f"-Pjar={jar}", *([f"-Petiket={etiket}"] if etiket else []), f"-Pad={bilgi['ad']}", f"-Psurum={bilgi['surum']}",
             f"-Pmc={bilgi['mc']}", f"-Pyukleyici_turu={bilgi['yukleyici']}",
             f"-Psadece_sunucu={'true' if bilgi['sadece_sunucu'] else 'false'}"]
    komut.append("-PdryRun" if prova else "-q")
    print((t("PROVA: ", "DRY RUN: ") if prova else t("Yükleniyor: ", "Uploading: ")) + ", ".join(g.removeprefix("publish") for g in gorevler))
    # Gradle'a yalnızca çalışacak görevlerin anahtarı verilir; provada gerçek anahtar hiç verilmez.
    gerekenler = {"publishModrinth": "MODRINTH_TOKEN", "publishCurseforge": "CURSEFORGE_TOKEN", "publishGithub": "GITHUB_TOKEN"}
    ekle = {}
    for gorev, ad in gerekenler.items():
        if gorev in gorevler:
            ekle[ad] = "dry-run" if prova else (anahtarlar.gh_token() if ad == "GITHUB_TOKEN" else anahtar(ad))
    r = gradle_calistir(komut, anahtarlar.temiz_ortam({k: v for k, v in ekle.items() if v}))
    if r != 0:
        hata(t("Yükleme başarısız (yukarıdaki çıktıya bak).", "Upload failed (see the output above)."))
    nexus_calistir()
    if not prova:
        changelog_arsivle()
        if mr_id:
            mr_ortam_ayarla(mr_id, bilgi["surum"], ayar["ortam"])
            mr_incelemeye_gonder(mr_id, incele)
        print(t("Bitti.", "Done."))


GECICI_DIZINLER = []
_GRADLE = []


def gecici_kok():
    """Anahtar taşıyabilen geçici klasörlerin yeri: Linux'ta kullanıcıya özel, bellekte duran ve oturum kapanınca
    silinen $XDG_RUNTIME_DIR/modyukle (0700); yoksa sistemin geçici klasörü. CLI, GUI ve MCP aynı yeri kullanır."""
    kok = os.environ.get("XDG_RUNTIME_DIR")
    if kok and Path(kok).is_dir():
        d = Path(kok) / "modyukle"
        try:
            d.mkdir(mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
            return d
        except OSError:
            pass
    return Path(tempfile.gettempdir())


def _ebeveyn_olunce_dur():
    """(Linux) modyukle öldürülürse (GUI 'Durdur', MCP zaman aşımı) Gradle da SIGTERM alsın, yetim kalıp yüklemeye devam etmesin."""
    try:
        import ctypes, signal
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except Exception:
        pass


def gradle_calistir(komut, env):
    p = subprocess.Popen(komut, env=env, preexec_fn=_ebeveyn_olunce_dur if sys.platform.startswith("linux") else None)
    _GRADLE.append(p)
    try:
        return p.wait()
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        _GRADLE.remove(p)


def eski_gecicileri_sil():
    """Öldürülmüş eski çalıştırmalardan kalan Gradle önbelleklerini siler (içlerinde anahtar olabilir)."""
    import shutil
    for d in [*gecici_kok().glob("modyukle-gradle-*"), *Path(tempfile.gettempdir()).glob("modyukle-gradle-*")]:
        m = re.match(r"modyukle-gradle-(\d+)-", d.name)
        if not m:
            continue
        try:
            os.kill(int(m.group(1)), 0)          # süreç hâlâ yaşıyorsa dokunma
            continue
        except ProcessLookupError:
            pass
        except (PermissionError, OSError):
            continue
        shutil.rmtree(d, ignore_errors=True)


def _sinyalle_cik(signum, _frame):
    raise SystemExit(128 + signum)   # finally blokları (geçici klasör silme, ayar geri yükleme) çalışsın


def main():
    """--prova: Gradle'ın dry-run'ı ayarlar.properties'i okuduğu için dosya geçici yazılır, bitince eski hâline döner."""
    import signal
    for s in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, s):
            signal.signal(getattr(signal, s), _sinyalle_cik)
    eski_gecicileri_sil()
    yedek = {}
    if "--prova" in sys.argv[1:]:
        for yol in (DIZIN / "modlar").glob("*/ayarlar.properties"):
            yedek[yol] = yol.read_text("utf-8")
        onceden_var = {d for d in (DIZIN / "modlar").iterdir() if d.is_dir()}
    try:
        _main()
    finally:
        import shutil
        for d in GECICI_DIZINLER:
            shutil.rmtree(d, ignore_errors=True)
        if yedek or "--prova" in sys.argv[1:]:
            for yol, metin in yedek.items():
                yol.write_text(metin, "utf-8")
            for d in (DIZIN / "modlar").iterdir():  # prova sırasında yeni açılan proje klasörünü sil
                if d.is_dir() and d not in onceden_var and not any(d.iterdir()) :
                    d.rmdir()


if __name__ == "__main__":
    main()
