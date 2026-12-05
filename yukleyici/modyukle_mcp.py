#!/usr/bin/env python3
"""Modyukle MCP server (stdio, JSON-RPC 2.0, standard library only).

Lets an AI agent (Hermes, Claude Desktop, …) use Modyukle: list projects, read jar metadata,
edit changelog / description / settings, and run uploads.

Safety: every action that touches a website runs as a DRY RUN unless the tool is called with
dry_run=false. modyukle.py questions (CurseForge project ID, Nexus page address, "submit for review?" …)
are answered from the `answers` list in order; if the list runs out, the run is stopped cleanly and the
pending question is returned so the agent can ask the user and call the tool again.

Run:  /usr/bin/python3 modyukle_mcp.py
"""
import json, os, re, select, subprocess, sys, time
from pathlib import Path

DIZIN = Path(__file__).resolve().parent
sys.path.insert(0, str(DIZIN))
import modyukle  # noqa: E402
import anahtarlar  # noqa: E402

modyukle.DIL = "en"   # messages from helper functions called directly (the agent reads English)

SURUM = "1.0.0"
PROTOKOLLER = ["2025-06-18", "2025-03-26", "2024-11-05"]
SOR_ISARETI = "\x1eSOR "
TOKENLAR = anahtarlar.TOKENLAR
PLATFORMLAR = ["modrinth", "github", "curseforge", "nexus"]
MODLAR = DIZIN / "modlar"
ACIKLAMALAR = DIZIN.parent / "aciklamalar"
CIKTI_SINIRI = 60_000


class AracHatasi(Exception):
    pass


# ---------- yardımcılar ----------
def proje_adi(ad):
    p = re.sub(r"[^a-z0-9_]+", "_", str(ad).lower().replace("-", "_")).strip("_")
    if not p:
        raise AracHatasi("Empty project name.")
    return p


def ortam(dil):
    env = anahtarlar.temiz_ortam()   # modyukle.py anahtarları kasadan kendisi okur; ortamda taşınmaz
    env["MODYUKLE_GUI"] = "1"          # sorular \x1eSOR satırı olarak gelsin
    env["MODYUKLE_LANG"] = dil
    env["PYTHONUNBUFFERED"] = "1"
    return env


def modyukle_calistir(args, answers=None, dil="en", zaman_asimi=1800):
    """modyukle.py'yi çalıştırır; soruları answers'tan sırayla cevaplar."""
    cevaplar = [str(a) for a in (answers or [])]
    p = subprocess.Popen([sys.executable, str(DIZIN / "modyukle.py"), *args], cwd=str(DIZIN),
                         preexec_fn=modyukle._ebeveyn_olunce_dur if sys.platform.startswith("linux") else None,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=ortam(dil), text=True, bufsize=1)
    assert p.stdin is not None and p.stdout is not None
    cikti, sorular, bekleyen = [], [], None
    bitis = time.monotonic() + zaman_asimi
    zaman_doldu = False
    while True:
        kalan = bitis - time.monotonic()
        if kalan <= 0:
            zaman_doldu = True
            p.terminate()
            break
        hazir, _, _ = select.select([p.stdout], [], [], min(kalan, 1.0))
        if not hazir:
            if p.poll() is not None:
                break
            continue
        satir = p.stdout.readline()
        if not satir:
            break
        if satir.startswith(SOR_ISARETI):
            try:
                s = json.loads(satir[len(SOR_ISARETI):])
            except json.JSONDecodeError:
                s = {"soru": satir[len(SOR_ISARETI):].strip(), "varsayilan": ""}
            if cevaplar:
                cevap = cevaplar.pop(0)
                sorular.append({"question": s.get("soru", ""), "default": s.get("varsayilan", ""), "answer": cevap})
                cikti.append(anahtarlar.maskele(f"[question] {s.get('soru', '')} → answered: {cevap!r}\n"))
                p.stdin.write(cevap.replace("\n", " ") + "\n")
            else:
                bekleyen = {"question": s.get("soru", ""), "default": s.get("varsayilan", "")}
                cikti.append(anahtarlar.maskele(f"[question] {s.get('soru', '')} → NO ANSWER, stopping\n"))
                p.stdin.write("__MODYUKLE_IPTAL__\n")
            p.stdin.flush()
            continue
        cikti.append(anahtarlar.maskele(satir))   # satır satır, KISALTMADAN önce (kesilen anahtar artık eşleşmezdi)
    try:
        kod = p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        kod = p.wait()
    metin = "".join(cikti)
    if len(metin) > CIKTI_SINIRI:
        metin = metin[:CIKTI_SINIRI // 4] + "\n… (output truncated) …\n" + metin[-CIKTI_SINIRI * 3 // 4:]
    sonuc = {"exit_code": kod, "output": metin}
    if sorular:
        sonuc["answered_questions"] = sorular
    if cevaplar:
        sonuc["unused_answers"] = cevaplar
    if bekleyen:
        sonuc["pending_question"] = bekleyen
        sonuc["note"] = ("The run stopped at an unanswered question. Ask the user, then call the tool again with "
                         "`answers` containing the earlier answers plus the new one, in order.")
    if zaman_doldu:
        sonuc["note"] = f"Timed out after {zaman_asimi} s; the process was stopped."
    return sonuc, kod == 0 and not bekleyen and not zaman_doldu


def jar_yolu(jar):
    yol = Path(str(jar)).expanduser().resolve()
    if not yol.is_file():
        raise AracHatasi(f"File not found: {yol}")
    return yol


def dosya_oku(yol):
    return yol.read_text("utf-8") if yol.exists() else None


def aciklama_dosyasi(proje):
    yol = ACIKLAMALAR / f"{proje}.txt"
    if yol.exists():
        return yol
    for d in ACIKLAMALAR.glob("*.txt"):   # "Glowing Shield.txt" gibi adlar
        if proje_adi(d.stem) == proje:
            return d
    return yol


# ---------- araçlar ----------
def a_list_projects(_):
    projeler = []
    for d in sorted(MODLAR.iterdir() if MODLAR.exists() else []):
        if not d.is_dir() or d.name == "ornek":
            continue
        ayar = modyukle.ayar_oku(d / "ayarlar.properties")
        changelog = dosya_oku(d / "changelog.txt") or ""
        projeler.append({
            "project": d.name,
            "modrinth_id": ayar.get("modrinth_id", ""),
            "curseforge_id": ayar.get("curseforge_id", ""),
            "github_repo": ayar.get("github_repo", ""),
            "nexus": f"{ayar.get('nexus_oyun', 'minecraft')}/mods/{ayar['nexus_mod']}" if ayar.get("nexus_mod") else "",
            "changelog_pending": bool(changelog.strip()),
            "description_file": aciklama_dosyasi(d.name).exists(),
        })
    sadece_aciklama = sorted({proje_adi(f.stem) for f in ACIKLAMALAR.glob("*.txt")} - {p["project"] for p in projeler})
    return {"projects": projeler, "description_only (not uploaded yet)": sadece_aciklama}, True


def a_get_project(a):
    proje = proje_adi(a["project"])
    d = MODLAR / proje
    ac = aciklama_dosyasi(proje)
    arsiv = sorted(p.name for p in d.glob("changelog-*.txt")) if d.exists() else []
    return {
        "project": proje,
        "exists": d.exists(),
        "settings_file": str(d / "ayarlar.properties"),
        "settings": dosya_oku(d / "ayarlar.properties"),
        "changelog": dosya_oku(d / "changelog.txt"),
        "archived_changelogs": arsiv,
        "description_file": str(ac),
        "description": dosya_oku(ac),
    }, True


def a_jar_info(a):
    yol = jar_yolu(a["jar"])
    try:
        bilgi = modyukle.jar_bilgisi(yol)
    except SystemExit:
        raise AracHatasi(f"Could not read mod metadata from {yol} (not a NeoForge/Forge mod jar?).")
    return {"jar": str(yol), "modid": bilgi["modid"], "name": bilgi["ad"], "version": bilgi["surum"],
            "minecraft": bilgi["mc"], "loader": bilgi["yukleyici"], "required_deps": bilgi["gerekli"],
            "optional_deps": bilgi["istege"], "server_only": bilgi["sadece_sunucu"], "license": bilgi["lisans"],
            "description": bilgi["aciklama"], "suggested_project": proje_adi(bilgi["modid"])}, True


def a_find_jars(a):
    kok = Path(a.get("folder") or "~/Downloads").expanduser()
    if not kok.is_dir():
        raise AracHatasi(f"Folder not found: {kok}")
    haric = ("-sources", "-javadoc", "-slim", "-dev")
    jarlar = [p for p in kok.rglob("*.jar") if not p.stem.endswith(haric) and "/.gradle/" not in str(p)]
    jarlar.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return {"folder": str(kok), "jars": [
        {"path": str(p), "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}
        for p in jarlar[: int(a.get("limit", 20))]]}, True


def a_set_changelog(a):
    proje = proje_adi(a["project"])
    d = MODLAR / proje
    d.mkdir(parents=True, exist_ok=True)
    (d / "changelog.txt").write_text(a["text"].rstrip() + "\n", "utf-8")
    return {"written": str(d / "changelog.txt")}, True


def a_set_description(a):
    proje = proje_adi(a["project"])
    metin = a["text"]
    if "\n---\n" not in metin:
        raise AracHatasi("Format: a 'Short description: …' line, then a line with only '---', then the Markdown body.")
    ACIKLAMALAR.mkdir(exist_ok=True)
    yol = aciklama_dosyasi(proje)
    yol.write_text(metin.rstrip() + "\n", "utf-8")
    return {"written": str(yol)}, True


def a_set_setting(a):
    proje = proje_adi(a["project"])
    anahtar = str(a["key"]).strip()
    if anahtar not in modyukle.AYAR_KURALLARI:
        raise AracHatasi(f"Unknown key: {anahtar!r}. Allowed: {', '.join(modyukle.AYAR_KURALLARI)}")
    deger = str(a.get("value", "")).replace("\n", " ").strip()
    if deger and not re.fullmatch(modyukle.AYAR_KURALLARI[anahtar], deger):
        raise AracHatasi(f"Invalid value for {anahtar}: {deger!r}")
    d = MODLAR / proje
    d.mkdir(parents=True, exist_ok=True)
    yol = d / "ayarlar.properties"
    if not yol.exists():
        yol.write_text("# modyukle tarafından oluşturuldu. Boş bırakılan platforma yüklenmez.\n", "utf-8")
    modyukle.ayar_yaz(yol, {anahtar: deger})
    return {"written": str(yol), "settings": yol.read_text("utf-8")}, True


def a_status(_):
    durum = {}
    for ad in TOKENLAR:
        deger, yer = anahtarlar.oku(ad), anahtarlar.nerede(ad)
        durum[ad] = (f"set (…{deger[-4:]}, {yer})" if len(deger) > 8 else f"set ({yer})") if deger else "NOT SET"
    try:
        r = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, timeout=20,
                           env=anahtarlar.temiz_ortam(github=True))
        m = re.search(r"account (\S+)", r.stdout + r.stderr)
        gh = f"logged in as {m.group(1)}" if r.returncode == 0 and m else "NOT logged in (run: gh auth login --web)"
    except FileNotFoundError:
        gh = "gh (GitHub CLI) is not installed"
    kasa = anahtarlar.kasa_adi()
    return {"tokens": durum, "github": gh, "tool_dir": str(DIZIN),
            "key_store": f"system keyring ({kasa})" if kasa else f"fallback file, NOT encrypted ({anahtarlar.dosya_yolu()})",
            "note": "Keys are entered by the user in the Modyukle GUI (Settings → API keys); never ask the user to "
                    "paste a key into the chat."}, True


def bayraklar(a):
    b = []
    if a.get("dry_run", True):
        b.append("--prova")
    return b


def a_upload(a):
    pl = a["platforms"]
    pl = [pl] if isinstance(pl, str) else list(pl)
    pl = [p.strip().lower() for p in pl if p.strip()]
    if "hepsi" in pl or "all" in pl:
        platform = "hepsi"
    else:
        for p in pl:
            if p not in PLATFORMLAR:
                raise AracHatasi(f"Unknown platform: {p} (use {', '.join(PLATFORMLAR)} or all)")
        if not pl:
            raise AracHatasi("No platform given.")
        platform = ",".join(pl)
    args = [platform, proje_adi(a["project"]), str(jar_yolu(a["jar"])), *bayraklar(a)]
    if a.get("submit_review"):
        args.append("--incele")
    if a.get("file_name"):
        args.append(f"--dosya-adi={a['file_name']}")
    if a.get("tag"):
        args.append(f"--etiket={a['tag']}")
    if a.get("version"):
        args.append(f"--surum={a['version']}")
    if a.get("source_workspace"):
        ws = Path(a["source_workspace"]).expanduser()
        sorun = modyukle.kaynak_dizini_sorunu(ws)
        if sorun:
            raise AracHatasi(sorun)
        args.append(f"--kaynak={ws.resolve()}")
    if a.get("exclude"):
        args.append("--haric=" + ",".join(a["exclude"]))
    return modyukle_calistir(args, a.get("answers"), a.get("language", "en"))


def a_github_readme(a):
    args = ["readme", proje_adi(a["project"]), *bayraklar(a)]
    if a.get("overwrite_manual"):
        args.append("--evet")
    return modyukle_calistir(args, a.get("answers"), a.get("language", "en"))


def a_nexus_page(a):
    args = ["sayfa", proje_adi(a["project"]), *bayraklar(a), "--evet"]
    return modyukle_calistir(args, a.get("answers"), a.get("language", "en"))


def a_push_source(a):
    ws = Path(a["workspace"]).expanduser()
    sorun = modyukle.kaynak_dizini_sorunu(ws)
    if sorun:
        raise AracHatasi(sorun)
    args = ["kaynak", proje_adi(a["project"]), str(ws.resolve()), *bayraklar(a)]
    if a.get("exclude"):
        args.append("--haric=" + ",".join(a["exclude"]))
    return modyukle_calistir(args, a.get("answers"), a.get("language", "en"))


# ---------- araç tanımları ----------
PROJE = {"type": "string", "description": "Project name, e.g. ardinyos_biomes (hyphens/case are normalised)."}
DRY = {"type": "boolean", "default": True,
       "description": "Dry run (default true): shows what would happen, changes nothing online. "
                      "Set false ONLY after the user explicitly confirmed the real action."}
CEVAPLAR = {"type": "array", "items": {"type": "string"},
            "description": "Answers to modyukle's interactive questions, in the order they are asked "
                           "(empty string = accept the default). If a question is left unanswered the run stops "
                           "and returns `pending_question`."}
DIL_ = {"type": "string", "enum": ["en", "tr"], "default": "en", "description": "Language of modyukle's output."}
HARIC = {"type": "array", "items": {"type": "string"}, "description": "Extra folder names to leave out of the source push."}

ARACLAR = [
    ("status", "Show which API keys are configured (masked) and whether the GitHub CLI is logged in.",
     {}, [], a_status, True),
    ("list_projects", "List registered mod projects with their Modrinth/CurseForge/GitHub/Nexus IDs and whether a "
     "changelog is waiting to be published.", {}, [], a_list_projects, True),
    ("get_project", "Read a project's ayarlar.properties (settings), pending changelog and page description.",
     {"project": PROJE}, ["project"], a_get_project, True),
    ("jar_info", "Read name, version, Minecraft version, loader and dependencies from a mod jar.",
     {"jar": {"type": "string", "description": "Path to the .jar file."}}, ["jar"], a_jar_info, True),
    ("find_jars", "List mod jars in a folder (recursive, newest first). Default folder: ~/Downloads.",
     {"folder": {"type": "string"}, "limit": {"type": "integer", "default": 20}}, [], a_find_jars, True),
    ("set_changelog", "Overwrite the changelog for the next upload (yukleyici/modlar/<project>/changelog.txt). "
     "It is archived as changelog-<version>.txt after a real upload.",
     {"project": PROJE, "text": {"type": "string"}}, ["project", "text"], a_set_changelog, False),
    ("set_description", "Overwrite the page description aciklamalar/<project>.txt. Format: 'Short description: …' "
     "line, a '---' line, then the Markdown body. Used for new Modrinth projects, GitHub READMEs and Nexus pages.",
     {"project": PROJE, "text": {"type": "string"}}, ["project", "text"], a_set_description, False),
    ("set_setting", "Set one key in the project's ayarlar.properties (e.g. curseforge_id, ortam, gerekli, "
     "gerekli_curseforge, nexus_mod, github_dal). Empty value disables a platform ID.",
     {"project": PROJE, "key": {"type": "string"}, "value": {"type": "string"}}, ["project", "key", "value"],
     a_set_setting, False),
    ("upload", "Upload a mod jar to Modrinth / GitHub Releases / CurseForge / Nexus Mods (creates the Modrinth draft "
     "or GitHub repo if missing; skips platforms where this version already exists). DRY RUN unless dry_run=false.",
     {"platforms": {"oneOf": [{"type": "array", "items": {"type": "string", "enum": PLATFORMLAR + ["all"]}},
                              {"type": "string"}],
                    "description": "List of modrinth, github, curseforge, nexus — or 'all'."},
      "project": PROJE, "jar": {"type": "string", "description": "Path to the mod jar."}, "dry_run": DRY,
      "submit_review": {"type": "boolean", "default": False,
                        "description": "Submit a draft Modrinth project for review without asking."},
      "file_name": {"type": "string", "description": "Upload under this file name (default: the jar's own name)."},
      "tag": {"type": "string", "description": "GitHub release tag (default v<version>)."},
      "version": {"type": "string", "description": "Override the version number read from the jar's mods.toml."},
      "source_workspace": {"type": "string", "description": "MCreator workspace whose source is committed to the "
                           "GitHub repo before the release."},
      "exclude": HARIC, "answers": CEVAPLAR, "language": DIL_},
     ["platforms", "project", "jar"], a_upload, False),
    ("update_github_readme", "Write the GitHub repo README.md and description from aciklamalar/<project>.txt. "
     "DRY RUN unless dry_run=false.",
     {"project": PROJE, "dry_run": DRY, "overwrite_manual": {"type": "boolean", "default": False,
      "description": "Also overwrite a README that was edited by hand."}, "answers": CEVAPLAR, "language": DIL_},
     ["project"], a_github_readme, False),
    ("update_nexus_page", "Convert aciklamalar/<project>.txt to BBCode and update the Nexus Mods page summary + "
     "description. DRY RUN (preview) unless dry_run=false.",
     {"project": PROJE, "dry_run": DRY, "answers": CEVAPLAR, "language": DIL_}, ["project"], a_nexus_page, False),
    ("push_source", "Commit an MCreator workspace's source code to the project's GitHub repo (build output, run/, "
     "MCreator/ etc. excluded). DRY RUN unless dry_run=false.",
     {"project": PROJE, "workspace": {"type": "string"}, "dry_run": DRY, "exclude": HARIC,
      "answers": CEVAPLAR, "language": DIL_}, ["project", "workspace"], a_push_source, False),
]
ARAC_ISLEV = {ad: islev for ad, _, _, _, islev, _ in ARACLAR}


def arac_listesi():
    liste = []
    for ad, aciklama, ozellikler, gerekli, _, salt_okunur in ARACLAR:
        liste.append({
            "name": ad, "description": aciklama,
            "inputSchema": {"type": "object", "properties": ozellikler, "required": gerekli},
            "annotations": {"readOnlyHint": salt_okunur, "destructiveHint": False,
                            "openWorldHint": ad in ("upload", "update_github_readme", "update_nexus_page", "push_source")},
        })
    return liste


# ---------- JSON-RPC ----------
def hata_sonucu(metin):
    return {"content": [{"type": "text", "text": anahtarlar.maskele(metin)}], "isError": True}


def gonder(mesaj):
    sys.stdout.write(json.dumps(mesaj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def isle(m):
    yontem, kimlik, params = m.get("method"), m.get("id"), m.get("params") or {}
    if yontem == "initialize":
        istenen = params.get("protocolVersion")
        return {"protocolVersion": istenen if istenen in PROTOKOLLER else PROTOKOLLER[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "modyukle", "version": SURUM},
                "instructions": "Modyukle uploads Minecraft mods to Modrinth, CurseForge, GitHub Releases and Nexus "
                                "Mods. Always do a dry run first and show its output; only call with dry_run=false "
                                "after the user confirms. Answer interactive questions via `answers`."}
    if yontem == "ping":
        return {}
    if yontem == "tools/list":
        return {"tools": arac_listesi()}
    if yontem == "tools/call":
        anahtarlar.maske_yenile()   # anahtarlar başka süreçte (GUI, gh) değişmiş olabilir
        ad = params.get("name")
        if ad not in ARAC_ISLEV:
            raise LookupError(f"Unknown tool: {ad}")
        try:
            sonuc, basarili = ARAC_ISLEV[ad](params.get("arguments") or {})
        except AracHatasi as e:
            return hata_sonucu(f"ERROR: {e}")
        except KeyError as e:
            return hata_sonucu(f"ERROR: missing argument {e}")
        except Exception as e:  # noqa: BLE001
            return hata_sonucu(f"ERROR: {type(e).__name__}: {e}")
        # Everything returned here reaches the AI model: mask any known key value, whatever produced it.
        metin = anahtarlar.maskele(json.dumps(sonuc, ensure_ascii=False, indent=2))
        return {"content": [{"type": "text", "text": metin}],
                "structuredContent": json.loads(metin), "isError": not basarili}
    if kimlik is None:      # bildirimler (notifications/initialized, cancelled …)
        return None
    raise LookupError(f"Method not found: {yontem}")


def main():
    for satir in sys.stdin:
        satir = satir.strip()
        if not satir:
            continue
        try:
            m = json.loads(satir)
        except json.JSONDecodeError:
            gonder({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        kimlik = m.get("id")
        try:
            sonuc = isle(m)
        except LookupError as e:
            if kimlik is not None:
                gonder({"jsonrpc": "2.0", "id": kimlik, "error": {"code": -32601, "message": str(e)}})
            continue
        except Exception as e:  # noqa: BLE001
            if kimlik is not None:
                gonder({"jsonrpc": "2.0", "id": kimlik, "error": {"code": -32603, "message": anahtarlar.maskele(str(e))}})
            continue
        if kimlik is not None and sonuc is not None:
            gonder({"jsonrpc": "2.0", "id": kimlik, "result": sonuc})


if __name__ == "__main__":
    main()
