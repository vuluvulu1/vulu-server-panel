from fastapi.templating import Jinja2Templates

from . import __version__, i18n, permissions, ui
from .services.minecraft import LOADER_NAMES
from .config import BASE_DIR
from .services.updater import updater

templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
_STATIC = BASE_DIR / "app" / "static"


def asset_v() -> int:
    """En son değişen statik dosyanın zamanı: /static/... adreslerine ?v= olarak eklenir (önbellek tazelenir)."""
    try:
        return int(max(p.stat().st_mtime for p in _STATIC.rglob("*") if p.is_file()))
    except (OSError, ValueError):
        return 0


# Tüm şablonlarda erişilebilir. themes() çağrılabilir olduğu için
# yeni tema dosyası eklemek sunucuyu yeniden başlatmayı gerektirmez.
templates.env.globals.update(
    brand=ui.BRAND,
    nav_items=ui.NAV_ITEMS,
    themes=ui.list_themes,
    default_theme=ui.DEFAULT_THEME,
    asset_v=asset_v,
    version=__version__,
    panel_update=lambda: updater.state["latest"] if updater.state["available"] else None,
    source_url=ui.SOURCE_URL,
    _=i18n.gettext,
    user_of=permissions.current,
    can=permissions.can,
    loader_name=lambda v: LOADER_NAMES.get(v or "", v or "?"),
    lang=i18n.get_lang,
    langs=i18n.LANGS,
    i18n_catalog=lambda: i18n.catalog(i18n.get_lang()),
)
