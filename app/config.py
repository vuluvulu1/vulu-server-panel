import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Verinin durduğu yer panelin kendi klasörüdür; VULU_HOME yalnızca testler ve denemeler içindir
HOME_DIR = Path(os.environ["VULU_HOME"]).resolve() if os.environ.get("VULU_HOME") else BASE_DIR
DATA_DIR = HOME_DIR / "data"
INSTANCES_DIR = HOME_DIR / "instances"
DB_PATH = DATA_DIR / "panel.db"

from . import panel_settings as _ps  # noqa: E402

# Panelden değiştirilen ayarlar (data/panel-settings.json) .env'in üzerine yazar
_PANEL = _ps.load(DATA_DIR)
HOST = _PANEL.get("host") or os.getenv("PANEL_HOST", "127.0.0.1")
PORT = int(_PANEL.get("port") or os.getenv("PANEL_PORT", "8000"))
SUPERVISED = os.getenv("VULU_SUPERVISED") == "1"          # run.py gözetiminde mi (panelden yeniden başlatma için)

RUNTIMES_DIR = HOME_DIR / "runtimes"

# Dış servis adresleri (testlerde sahte sunucuya yönlendirmek için env ile değiştirilebilir)
ADOPTIUM_API = os.getenv("VULU_ADOPTIUM_API", "https://api.adoptium.net/v3")
MOJANG_MANIFEST_URL = os.getenv(
    "VULU_MOJANG_MANIFEST", "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
)

PAPER_API = os.getenv("VULU_PAPER_API", "https://fill.papermc.io/v3")
CACHE_DIR = DATA_DIR / "cache"

# İsteğe bağlı iletişim bilgisi (e-posta ya da site): dış servislere giden User-Agent'ta kullanılır.
PANEL_CONTACT = (_PANEL["contact"] if "contact" in _PANEL else os.getenv("PANEL_CONTACT", "")).strip()
# Dış servisler (PaperMC, Modrinth…) istemciyi tanımlayan bir User-Agent ister. Varsayılan iletişim projenin
# GitHub adresidir; kullanıcı panelden kendi e-postasını/sitesini yazarsa o kullanılır.
from . import __version__ as _VERSION                     # noqa: E402
PROJECT_URL = "https://github.com/vuluvulu1/vulu-server-panel"
USER_AGENT = f"vulu-server-panel/{_VERSION} ({PANEL_CONTACT or PROJECT_URL})"

# Panele hangi adreslerle girilebilir (DNS rebinding koruması). Varsayılan: sadece yerel.
# VDS'te alan adın için: PANEL_ALLOWED_HOSTS=panel.alanadin.com
ALLOWED_HOSTS_EXTRA = (_PANEL["allowed_hosts"] if "allowed_hosts" in _PANEL else
                       [h.strip().lower() for h in os.getenv("PANEL_ALLOWED_HOSTS", "").split(",") if h.strip()])

FABRIC_API = os.getenv("VULU_FABRIC_API", "https://meta.fabricmc.net/v2")

FORGE_MAVEN = os.getenv("VULU_FORGE_MAVEN", "https://maven.minecraftforge.net")
NEOFORGE_MAVEN = os.getenv("VULU_NEOFORGE_MAVEN", "https://maven.neoforged.net/releases")

MODRINTH_API = os.getenv("VULU_MODRINTH_API", "https://api.modrinth.com/v2")
# Mod dosyaları yalnızca bu sunuculardan indirilir (başka adrese yönlendirilen dosyalar reddedilir)
MODRINTH_CDN_HOSTS = [h.strip().lower() for h in os.getenv("VULU_MODRINTH_CDN", "cdn.modrinth.com,cdn-raw.modrinth.com").split(",") if h.strip()]

# FTB modpack'leri (herkese açık API, anahtar gerekmez)
FTB_API = os.getenv("VULU_FTB_API", "https://api.feed-the-beast.com/v1/modpacks/public")
# Testler için ek indirme sunucuları (normalde boş); CurseForge ve FTB dosyaları yalnızca kendi sunucularından iner
PACK_EXTRA_HOSTS = {h.strip().lower() for h in os.getenv("VULU_PACK_HOSTS", "").split(",") if h.strip()}

BACKUPS_DIR = DATA_DIR / "backups"

PLAYIT_API = os.getenv("VULU_PLAYIT_API", "https://api.playit.gg")
# Panel güncellemeleri: GitHub'daki son release (testlerde sahte sunucuya yönlendirilebilir)
PANEL_RELEASES_API = os.getenv("VULU_PANEL_RELEASES_API", "https://api.github.com/repos/vuluvulu1/vulu-server-panel/releases/latest")
# Güncelleme dosyaları yalnızca bu sunuculardan indirilir (GitHub release dosyaları bu adreslere yönlendirir)
PANEL_UPDATE_HOSTS = {h.strip().lower() for h in os.getenv(
    "VULU_PANEL_UPDATE_HOSTS", "github.com,objects.githubusercontent.com,release-assets.githubusercontent.com").split(",") if h.strip()}

# "vulu Launcher'a özel" sunucular: oyuncular vulu hesabıyla doğrulanır, skinler vulu-api'den gelir
VULU_API = os.getenv("VULU_API", "https://vuluvulu.com.tr/api").rstrip("/")
AUTHLIB_LATEST_URL = os.getenv("VULU_AUTHLIB_LATEST", "https://authlib-injector.yushi.moe/artifact/latest.json")
MOJANG_PROFILE_API = os.getenv("VULU_MOJANG_PROFILE_API", "https://api.mojang.com/users/profiles/minecraft/")
# Testler için ek Mojang indirme sunucuları (normalde boş)
MOJANG_EXTRA_HOSTS = {h.strip().lower() for h in os.getenv("VULU_MOJANG_HOSTS", "").split(",") if h.strip()}
