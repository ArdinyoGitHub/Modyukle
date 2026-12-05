"""API key storage shared by modyukle.py, the GUI and the MCP server.

Reading order: environment variable -> the system keyring (KWallet / GNOME Keyring, through the
`keyring` package) -> fallback file.
The fallback file is used only when no keyring is available; it is readable by the owner only but
NOT encrypted, and the GUI says so.

Keys are never written to a command line (argv is visible in `ps`) and never exported to a shell.
Older versions kept them as exported fish universal variables (`set -Ux`); they are moved into the
keyring the first time they are needed and deleted from fish.
"""
import json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

SERVIS = "modyukle"                                   # keyring "service" name
TOKENLAR = ("MODRINTH_TOKEN", "CURSEFORGE_TOKEN", "NEXUS_TOKEN")
GITHUB_ORTAM = ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
DOSYA_ADI = "keys.json"
MASKE = "***"
_AD = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
_FISH_ISARET = "@@MODYUKLE@@"

_gizli_onbellek = None
_fish_denendi = False


def _ad_dogrula(ad):
    if not _AD.fullmatch(ad or ""):
        raise ValueError(f"Invalid key name: {ad!r}")


def ayar_dizini():
    """Per-user config folder (MODYUKLE_CONFIG_DIR overrides it, e.g. for tests)."""
    if os.environ.get("MODYUKLE_CONFIG_DIR"):
        return Path(os.environ["MODYUKLE_CONFIG_DIR"])
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Modyukle"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Modyukle"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "modyukle"


def dosya_yolu():
    return ayar_dizini() / DOSYA_ADI


# ---------- OS keyring ----------
_GUVENSIZ = ("keyring.backends.null", "keyring.backends.fail", "keyrings.alt")   # discard / plaintext files


def _arka_uclar(kr):
    """The real backends behind keyring's ChainerBackend (or the backend itself)."""
    return list(getattr(kr, "backends", None) or [kr])


def kasa():
    """The `keyring` module if a real, encrypted keyring is usable, otherwise None.
    MODYUKLE_KEYSTORE=file forces the fallback file (headless machines, tests)."""
    if os.environ.get("MODYUKLE_KEYSTORE", "").strip().lower() == "file":
        return None
    try:
        import keyring
        kr = keyring.get_keyring()
    except Exception:
        return None
    uclar = _arka_uclar(kr)
    if not uclar or any(type(b).__module__.startswith(_GUVENSIZ) for b in uclar):
        return None
    return keyring


def kasa_adi():
    """Name of the backend that actually stores the keys, e.g. 'SecretService' (KWallet / GNOME Keyring)."""
    kr = kasa()
    if not kr:
        return ""
    b = _arka_uclar(kr.get_keyring())[0]
    return type(b).__module__.rsplit(".", 1)[-1] if type(b).__name__ in ("Keyring", "DBusKeyring") else type(b).__name__


# ---------- fallback file (owner-only, not encrypted) ----------
def _dosya_oku():
    yol = dosya_yolu()
    try:
        if os.name == "posix" and yol.stat().st_mode & 0o077:   # someone widened the permissions -> fix them
            os.chmod(yol, 0o600)
        d = json.loads(yol.read_text("utf-8"))
        return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _dosya_yaz(d):
    yol = dosya_yolu()
    if not d:
        yol.unlink(missing_ok=True)
        return
    klasor = yol.parent
    klasor.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(klasor, 0o700)
    except OSError:
        pass
    fd, gecici = tempfile.mkstemp(dir=klasor, prefix=".keys-", suffix=".tmp")   # mkstemp creates it as 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(gecici, yol)
    except BaseException:
        Path(gecici).unlink(missing_ok=True)
        raise


# ---------- child processes ----------
def temiz_ortam(ekle=None, github=False):
    """A copy of the environment WITHOUT the upload keys, for every helper process (gh, git, fish, builds).
    github=True keeps GITHUB_TOKEN / GH_TOKEN (gh and git may be authenticated that way); otherwise they are
    removed too. `ekle` adds back only what that process really needs."""
    cikar = TOKENLAR if github else TOKENLAR + GITHUB_ORTAM
    env = {k: v for k, v in os.environ.items() if k not in cikar}
    env.update(ekle or {})
    return env


# ---------- legacy fish universal variables ----------
def _fish():
    return shutil.which("fish")


def _fish_degiskenleri():
    """Names among TOKENLAR that the fish universal-variable file mentions (no fish start needed)."""
    yol = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "fish" / "fish_variables"
    try:
        metin = yol.read_text("utf-8", "replace")
    except OSError:
        return []
    return [ad for ad in TOKENLAR if re.search(rf"^SETUVAR (?:--export )?{ad}:", metin, re.M)]


def _fish_oku(ad):
    _ad_dogrula(ad)          # the name is interpolated into the fish script, so it must be a plain identifier
    fish = _fish()
    if not fish:
        return ""
    try:   # keys removed from fish's environment, so $NAME is the universal variable, not an inherited copy
        r = subprocess.run([fish, "-c", f"set -q -U {ad}; and printf '{_FISH_ISARET}%s' \"${ad}\""],
                           capture_output=True, text=True, timeout=15, env=temiz_ortam())
    except Exception:
        return ""
    return r.stdout.rsplit(_FISH_ISARET, 1)[1].strip() if _FISH_ISARET in r.stdout else ""


def _fish_sil(ad):
    _ad_dogrula(ad)
    fish = _fish()
    if fish:
        subprocess.run([fish, "-c", f"set -e -U {ad}; true"], capture_output=True, text=True, timeout=15,
                       env=temiz_ortam())


def fishten_tasi(adlar=TOKENLAR):
    """Move legacy fish universal variables into the keyring (or the fallback file), then delete them
    from fish. A key that is already stored here is kept (it is newer). Returns the moved names."""
    tasinan = []
    for ad in adlar:
        deger = _fish_oku(ad)
        if not deger:
            continue
        if not _kayitli(ad):
            _sakla(ad, deger)
            if _kayitli(ad) != deger:
                raise RuntimeError(f"{ad}: could not verify the stored key; it was left in fish.")
        _fish_sil(ad)
        tasinan.append(ad)
    return tasinan


def _fish_tasimayi_dene():
    """Once per process, whether or not the key is also in the environment (old versions EXPORTED it,
    so processes started from fish inherit a copy that would otherwise hide the universal variable)."""
    global _fish_denendi
    if _fish_denendi:
        return
    _fish_denendi = True
    # Only into the real, default store: never move keys into a test/overridden location.
    if os.environ.get("MODYUKLE_CONFIG_DIR") or os.environ.get("MODYUKLE_KEYSTORE") \
            or os.environ.get("MODYUKLE_FISH_TASIMA", "1") == "0":
        return
    adlar = _fish_degiskenleri()
    if adlar and _fish():
        try:
            fishten_tasi(adlar)
        except Exception:
            pass


# ---------- public API ----------
def _kayitli(ad):
    """Stored value (keyring, then fallback file), ignoring the environment."""
    kr = kasa()
    if kr:
        try:
            deger = kr.get_password(SERVIS, ad)
            if deger:
                return deger
        except Exception:      # locked / access denied -> try the file
            pass
    return _dosya_oku().get(ad, "")


def _sakla(ad, deger):
    kr = kasa()
    dosya = _dosya_oku()
    if kr:
        kr.set_password(SERVIS, ad, deger)
        if kr.get_password(SERVIS, ad) != deger:
            raise RuntimeError("The keyring did not keep the value.")
        if ad in dosya:          # moved into the keyring -> no plaintext copy left behind
            del dosya[ad]
            _dosya_yaz(dosya)
    else:
        dosya[ad] = deger
        _dosya_yaz(dosya)


def oku(ad):
    """Key value or ''. Environment first (CI, one-off overrides), then the store."""
    _ad_dogrula(ad)
    if ad in TOKENLAR:
        _fish_tasimayi_dene()
    if os.environ.get(ad):
        return os.environ[ad]
    return _kayitli(ad) or ""


def nerede(ad):
    """'env', 'keyring', 'file' or '' — where oku() finds the key."""
    _ad_dogrula(ad)
    if os.environ.get(ad):
        return "env"
    kr = kasa()
    if kr:
        try:
            if kr.get_password(SERVIS, ad):
                return "keyring"
        except Exception:
            pass
    return "file" if _dosya_oku().get(ad) else ""


def yaz(ad, deger):
    """Store a key (empty value = delete it). Raises on failure."""
    _ad_dogrula(ad)
    deger = (deger or "").strip()
    if deger:
        _sakla(ad, deger)
    else:
        kr = kasa()
        if kr:
            from keyring.errors import PasswordDeleteError
            try:
                kr.delete_password(SERVIS, ad)
            except PasswordDeleteError:     # nothing stored
                pass
        dosya = _dosya_oku()
        if ad in dosya:
            del dosya[ad]
            _dosya_yaz(dosya)
    os.environ.pop(ad, None)     # the saved value is now the one this process uses
    maske_yenile()


def gh_token():
    """GitHub token from the gh CLI (asked without any upload key in gh's environment)."""
    for ad in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(ad):
            return os.environ[ad]
    gh = shutil.which("gh")
    if not gh:
        return ""
    try:
        return subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=15,
                              env=temiz_ortam(github=True)).stdout.strip()
    except Exception:
        return ""


def maske_yenile():
    """Forget the cached secret list (keys saved elsewhere, gh login/logout): rebuilt on the next use."""
    global _gizli_onbellek
    _gizli_onbellek = None


def gizli_degerler():
    """Every secret value this process knows — environment AND stored value of each key, plus the GitHub
    token — longest first, for masking and for the source-code scan."""
    global _gizli_onbellek
    if _gizli_onbellek is None:
        degerler = {gh_token()} | {os.environ.get(ad, "") for ad in TOKENLAR + GITHUB_ORTAM}
        degerler |= {_kayitli(ad) for ad in TOKENLAR}
        _gizli_onbellek = sorted((d for d in degerler if len(d) >= 8), key=len, reverse=True)
    return _gizli_onbellek


def maskele(metin):
    """Replace every known secret value in text with ***."""
    for deger in gizli_degerler():
        if deger in metin:
            metin = metin.replace(deger, MASKE)
    return metin
