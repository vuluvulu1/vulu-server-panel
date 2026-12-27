"""Çökme analizcisi: sunucu çöktüğünde konsol çıktısını ve yeni crash raporunu okuyup bilinen
hata kalıplarına göre Türkçe neden + öneri üretir.

Yalnızca okuma yapar; dosya boyutları sınırlıdır. Her bulgu:
  {"key", "title", "detail", "fix", "mods": [{"file", "id"}]}  (aynı anahtar bir kez raporlanır)
`mods`: bulgunun işaret ettiği, sunucuda gerçekten kurulu ve açık olan mod dosyaları; arayüz bunlar için "kapat" düğmesi gösterir.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from ..i18n import _t
from .modcheck import BUILTIN, jar_index

REPORT_MAX = 512 * 1024           # crash raporundan okunacak en fazla bayt
CONSOLE_LINES = 600                # konsolun son kaç satırı incelenir
MAX_LIST = 12

_ID = r"[a-z0-9_.\-]{1,64}"


def _latest_report(folder: Path, since: float) -> tuple[str, str]:
    """Bu çalıştırmadan sonra yazılmış en yeni crash raporu (ad, içerik)."""
    d = folder / "crash-reports"
    if not d.is_dir():
        return "", ""
    best = None
    for p in d.glob("crash-*.txt"):
        try:
            st = p.stat()
        except OSError:
            continue
        if p.is_file() and st.st_mtime >= since - 5 and (best is None or st.st_mtime > best[0]):
            best = (st.st_mtime, p)
    if not best:
        return "", ""
    try:
        with open(best[1], "rb") as f:
            return best[1].name, f.read(REPORT_MAX).decode("utf-8", "replace")
    except OSError:
        return "", ""


def _uniq(items) -> list[str]:
    out = []
    for i in items:
        if i and i not in out:
            out.append(i)
    return out[:MAX_LIST]


def _provided_by(text: str) -> list[str]:
    """Açılırken hata veren modların kimlikleri."""
    return _uniq(re.findall(r"due to errors, provided by '(" + _ID + r")'", text)
                 + re.findall(r"Failed to create mod instance\. ModID: (" + _ID + r")", text)
                 + re.findall(r"\((" + _ID + r")\) (?:has failed to load correctly|encountered an error (?:during|while))", text))


def analyze(folder: Path, console: list[str], started_at: float | None = None) -> dict:
    report_name, report = _latest_report(folder, started_at or (time.time() - 600))
    text = "\n".join(console[-CONSOLE_LINES:]) + "\n" + report
    found: list[dict] = []

    blamed: dict[str, tuple[list[str], list[str]]] = {}              # bulgu → (mod kimlikleri, dosya adları)

    def add(key, title, detail, fix, ids=(), files=()):
        if not any(f["key"] == key for f in found):
            found.append({"key": key, "title": title, "detail": detail, "fix": fix, "mods": []})
            blamed[key] = (_uniq(ids), _uniq(files))

    # --- Java sürümü ---
    if m := re.search(r"UnsupportedClassVersionError.*?class file version (\d+)\.0", text):
        need = int(m.group(1)) - 44
        add("java", _t('Java {need} gerekiyor', need=need),
            _t('Sunucu dosyası Java {need} ile derlenmiş, ama daha eski bir Java ile başlatıldı.', need=need),
            _t('Ayarlar → Java\'dan "Otomatik" ya da Java {need} seç.', need=need))

    # --- bellek ---
    if "insufficient memory for the Java Runtime" in text or "Could not reserve enough space for object heap" in text:
        add("ram-start", _t("Bilgisayarda yeterli boş bellek yok"),
            _t("Java, ayarlanan RAM'i işletim sisteminden alamadı."),
            _t("Diğer programları kapat ya da sunucunun RAM ayarını düşür."))
    elif re.search(r"java\.lang\.OutOfMemoryError: (Java heap space|GC overhead)", text):
        add("ram-heap", _t("Sunucunun belleği doldu"),
            _t("Oyun sırasında ayrılan RAM yetmedi (çok mod, geniş görüş mesafesi ya da çok oyuncu)."),
            _t("Ayarlar'dan RAM'i artır ya da server.properties'te view-distance/simulation-distance değerlerini düşür."))

    # --- port ---
    if re.search(r"FAILED TO BIND TO PORT|BindException|Address already in use", text):
        add("port", _t("Port kullanımda"),
            _t("Sunucunun portunu başka bir program (ya da başka bir sunucu) kullanıyor."),
            _t("Diğer sunucuyu kapat ya da Ayarlar'dan farklı bir port seç."))

    # --- EULA ---
    if "You need to agree to the EULA" in text:
        add("eula", _t("EULA kabul edilmemiş"),
            _t("Minecraft sunucusu eula.txt içinde eula=true görmeden açılmaz."),
            _t("Dosyalar'dan eula.txt'yi aç ve eula=true yap (Minecraft EULA'sını kabul etmiş olursun)."))

    # --- dünya kilidi / bozuk dünya ---
    if "session.lock" in text and ("already locked" in text or "LevelStorageException" in text):
        add("lock", _t("Dünya başka bir süreç tarafından kullanılıyor"),
            _t("Aynı dünya klasörünü kullanan başka bir sunucu ya da kapanmamış eski bir Java süreci var."),
            _t("Görev Yöneticisi'nde kalan java.exe süreçlerini kapat ve yeniden dene."))
    if re.search(r"(Failed to load level|Exception reading .*level\.dat|Corrupted chunk)", text):
        add("world", _t("Dünya verisi okunamadı"),
            _t("level.dat ya da bazı bölge dosyaları bozuk olabilir."),
            _t("Yedekler'den son sağlam yedeği geri yükle."))

    # --- eksik bağımlılık: Fabric ---
    fab, needy = [], []
    for m in re.finditer(r"Mod '([^'\n]{1,80})' \(([^)\n]{1,64})\)[^\n]{0,40}? requires ([^\n]{1,200}?), which is missing", text):
        tail = m.group(3)
        needy.append(m.group(2))
        ids = re.findall(r"\((" + _ID + r")\)", tail)              # "... of mod 'Cloth Config' (cloth-config)"
        dep = ids[-1] if ids else tail.split()[-1].strip("'")      # "... any version of fabric-api"
        fab.append((m.group(1), dep))
    # --- eksik bağımlılık: Forge / NeoForge ---
    forge = re.findall(r"Mod ID: '(" + _ID + r")', Requested by: '(" + _ID + r")'", text)
    forge += re.findall(r"Missing (?:mandatory )?dependenc(?:y|ies)[^\n]{0,40}?'?(" + _ID + r")'?[^\n]{0,40}?(?:for|required by) '?(" + _ID + r")'?", text)
    missing = _uniq([_t('{dep} (isteyen: {v1})', dep=dep, v1=who.strip()) for who, dep in fab] + [_t('{dep} (isteyen: {who})', dep=dep, who=who) for dep, who in forge])
    if missing or re.search(r"Incompatible mods? found|Missing or unsupported mandatory dependencies", text):
        add("deps", _t("Eksik ya da uyumsuz mod bağımlılığı"),
            (_t("Eksik: ") + "; ".join(missing)) if missing else _t("Bazı modlar, bulunmayan ya da yanlış sürümdeki başka modları istiyor."),
            _t("Modlar penceresinde eksik bağımlılık listesine bak; eksik modu kur ya da sürümü uyumlu olanla değiştir. Bulamazsan onu isteyen modu kapatabilirsin."),
            ids=needy + [who for _dep, who in forge])

    # --- istemci modu sunucuda ---
    if re.search(r"(Attempted to load class net/minecraft/client|for invalid dist DEDICATED_SERVER|"
                 r"Environment type CLIENT is not allowed|net/minecraft/client/Minecraft)", text):
        files = _uniq(re.findall(r"Mod File: (?:.*[/\\])?([^/\\\n]{1,120}\.jar)", report))
        add("client", _t("İstemciye özel bir mod sunucuda yüklenmeye çalıştı"),
            (_t("Şüpheli: ") + ", ".join(files)) if files else _t("Bir mod yalnızca oyuncu tarafında çalışan kodu sunucuda çağırdı."),
            _t("Bu modu kapat (sunucuda gerekmez)."), files=files, ids=_provided_by(text))

    # --- açılışta hata veren mod (Fabric giriş noktası, Forge/NeoForge mod kurucusu) ---
    broken = _provided_by(text)
    if broken:
        add("entry", _t("Bir mod açılırken hata verdi"), _t("İlgili mod(lar): ") + ", ".join(broken),
            _t("Modun bu Minecraft ve yükleyici sürümüne uygun sürümünü kur ya da modu geçici olarak kapatıp dene."), ids=broken)

    # --- mixin ---
    mix = _uniq(re.findall(r"Mixin apply (?:for mod|failed) ([A-Za-z0-9_.\-]{1,64})", text) +
                re.findall(r"from mod ([a-z0-9_.\-]{1,64})\]?", text) if "Mixin" in text else [])
    if re.search(r"MixinApplyError|Mixin apply failed|InvalidMixinException|MixinTransformerError", text):
        add("mixin", _t("Modlar arasında uyumsuzluk (Mixin hatası)"),
            (_t("İlgili mod(lar): ") + ", ".join(mix)) if mix else _t("Bir mod, oyunun ya da başka bir modun kodunu değiştiremedi."),
            _t("Bu modun sunucu sürümüne (MC ve yükleyici) uygun sürümünü kur ya da modu geçici olarak kapatıp dene."), ids=mix)

    # --- aynı mod iki kez ---
    if re.search(r"[Dd]uplicate mods? found|DuplicateModsFoundException|Found a duplicate mod", text):
        dups = _uniq(re.findall(r"(?:Mod ID|mod) '(" + _ID + r")'[^\n]{0,40}from mod files?", text))
        add("dup", _t("Aynı mod iki kez kurulu"),
            (_t("Mod: ") + ", ".join(dups)) if dups else _t("mods klasöründe aynı modun iki farklı dosyası var."),
            _t("Eski sürümü kapat ya da Modlar penceresinden sil."), ids=dups)

    # --- donma ---
    if re.search(r"A single server tick took [\d.,]+ seconds|ServerHangWatchdog", text):
        add("watchdog", _t("Sunucu dondu ve kendini kapattı"),
            _t("Tek bir oyun döngüsü 60 saniyeden uzun sürdü (çok yük, sonsuz döngüye giren bir mod ya da yavaş disk)."),
            _t("Son eklenen modları kontrol et; gerekirse server.properties'te max-tick-time=-1 yapılabilir (sorunu gizler, çözmez)."))

    # --- crash raporunun "Suspected Mods" satırı ---
    if m := re.search(r"Suspected Mods?: ([^\n]{1,300})", report):
        s = m.group(1).strip()
        if s and s.lower() not in ("none", "unknown"):
            add("suspect", _t("Raporun şüphelendiği mod(lar)"), s, _t("Bu modu kapatıp sunucuyu yeniden başlatarak dene."),
                ids=re.findall(r"\((" + _ID + r")\)", s) or [x.strip() for x in s.split(",")])

    desc = ""
    if m := re.search(r"^Description: ([^\n]{1,200})", report, re.M):
        desc = m.group(1).strip()
    if any(ids or files for ids, files in blamed.values()):
        index = jar_index(folder / "mods")
        for f in found:
            ids, files = blamed[f["key"]]
            hits = [(x, i) for i in ids if i not in BUILTIN for x in index.get(i.lower(), [])] + [(x, "") for x in files if (folder / "mods" / x).is_file()]
            f["mods"] = [{"file": x, "id": i} for x, i in dict(reversed(hits)).items() if not x.endswith(".disabled")][:6]
    return {"items": found[:8], "report": report_name, "description": desc}


def console_lines(res: dict) -> list[str]:
    out = []
    if res.get("report"):
        out.append(_t("[panel] Çökme raporu: {f}", f=f"crash-reports/{res['report']}") + (f" ({res['description']})" if res.get("description") else ""))
    for f in res["items"]:
        out.append(_t("[panel] Neden: {title}. {detail}", title=f["title"], detail=f["detail"]))
        out.append(_t('[panel]   Öneri: {fix}', fix=f['fix']))
    if not res["items"]:
        out.append(_t("[panel] Bilinen bir çökme nedeni bulunamadı; konsolun son satırlarına ve crash-reports klasörüne bak."))
    return out
