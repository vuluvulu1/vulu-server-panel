# Yol Haritası

Bu belge, vulu Server Panel'in mevcut durumunu, tasarım kararlarını ve planlanan işleri özetler. Katkıda bulunmak isteyenler için bir başlangıç noktasıdır.

Gösterim: `[x]` tamamlandı · `[~]` kısmen / gerçek ortamda daha fazla doğrulama gerekiyor · `[ ]` planlanıyor

## 1. Genel durum

Güncel sürüm: **v0.5.0**.

| Alan | Durum |
|---|---|
| Süreç yönetimi, canlı konsol | ✅ |
| Panelden bağımsız sunucular (koşucu süreç) | ✅ panel yeniden başlatma, çökme ve yeniden bağlanma denendi |
| İzleme (CPU/RAM, oyuncu, TPS) | ✅ |
| Java, Paper, Fabric, Forge, NeoForge kurulumu | ✅ gerçek ortamda doğrulandı |
| Profiller, Modrinth mod kurulumu, mod tarayıcı | ✅ |
| Modpack (`.mrpack`) içe aktarma | ✅ gerçek ortamda doğrulandı (Modrinth'te bulunmayan modlar içeren paketlerde eksik mod kalabilir) |
| Sunucu ayarları, `server.properties` formu, silme | ✅ gerçek ortamda doğrulandı |
| Dosya yöneticisi, yedekleme/geri yükleme | ✅ gerçek ortamda doğrulandı |
| Zamanlanmış restart/yedek, yedek saklama sınırı | 🔶 kod ve otomatik testler tamam, gerçek ortamda doğrulama bekliyor |
| Ayarlar sayfası (disk, Java yönetimi, önbellek) | ✅ gerçek ortamda doğrulandı |
| Yedek otomatik temizleme | 🔶 kod ve otomatik testler tamam, gerçek ortamda doğrulama bekliyor |
| Vanilla jar indirme | ✅ gerçek ortamda doğrulandı |
| Minecraft sürüm yükseltme | ✅ gerçek ortamda doğrulandı |
| Arayüz yenilemesi (sihirbaz, vulu teması, tema seçimi, ortalanmış düzen) | ✅ |
| İngilizce arayüz (dil seçimi) | 🔶 kod ve otomatik testler tamam, gerçek ortamda doğrulama bekliyor |
| Çift tıkla başlatıcı (`baslat.bat` / `baslat.sh`) | ✅ Windows'ta doğrulandı |
| Release paketi (`tools/build_release.py`, vulu imzalı) | ✅ |
| Giriş sistemi, ev ağından erişim | ✅ |
| Kullanıcılar ve roller | ✅ |
| CurseForge ve FTB paketleri, paket güncelleme/geri alma | ✅ FTB ve CurseForge gerçek ortamda doğrulandı (paket kurma, güncelleme, mod kurma, sunucunun açılması) |
| Android telefonda çalıştırma (Termux) | ⏳ sırada |
| Linux hizmeti ve HTTPS (`app/deploy/kur.sh`) | 🔶 yazıldı, gerçek sunucuda doğrulama bekliyor |

## 2. Mevcut özellikler

- **Sunucu yönetimi:** her sunucunun yanında küçük bir koşucu süreç (`services/process/runner.py`, yalnızca standart kütüphane) çalışır; Java'nın giriş/çıkışını o tutar, panel ona 127.0.0.1 üzerinden rastgele port ve belirteçle bağlanır (`data/run/<ad>.json`). Panel yeniden başlasa ya da çökse de sunucu açık kalır, panel açılınca yeniden bağlanır. Durumlar `stopped / preparing / starting / running / stopping / crashed`, düzgün durdurma, çökme tespiti, son 1000 satırlık konsol tamponu, WebSocket ile canlı akış. *Panel kapanınca sunucular açık kalsın* kapalıysa panel kapanırken durdurulur; panel çökerse ve 10 dakika içinde dönmezse koşucu sunucuyu kaydedip kapatır.
- **Kullanıcılar ve roller:** `app/permissions.py` — Yönetici / Operatör / Gözlemci. Yönetici olmayanlara yalnızca listedeki adresler açıktır (yeni adres kendiliğinden kapalıdır, `tests/test_users.py` denetler); istenirse kullanıcı başına sunucu listesi. Denetim `AuthMiddleware` içinde, konsol komutlarında ayrıca her komutta yapılır.
- **İzleme:** `psutil` ile süreç ağacının CPU/RAM kullanımı; RCON ile oyuncu listesi ve TPS (Paper `tps`, Forge `forge tps`, NeoForge `neoforge tps`; ondalık virgül biçimleri ayrıştırılır); Chart.js grafikleri (yerel dosya).
- **Java:** Mojang'ın sürüm verisinden gereken sürüm tespiti, Eclipse Temurin JRE, SHA-256 doğrulaması, `java -version` testi, `runtimes/java-N/`.
- **Kurucular:** Paper (Fill v3 API), Fabric (meta API), Forge ve NeoForge (resmi Maven + `--installServer`). Hepsi önbellekli ve yüzdeli ilerlemelidir. Başlatma türleri: `jar` ve `args-file`.
- **JVM:** Aikar ön ayarı, RAM kaydırıcısı, doğrulanmış ek argümanlar.
- **Profiller:** `profiles/*.json`, Pydantic ile doğrulanır; panelin yönettiği anahtarlar (`server-port`, `rcon.*`) yasaktır.
- **Modrinth modları:** sürüm seçimi (release öncelikli), `required` bağımlılıklar, istemci-only atlama, SHA-512 doğrulaması; yalnızca panelin kurduğu dosyalar yönetilir (`.vulu-mods.json`).
- **Mod tarayıcı:** arama, tek tıkla kurulum, kurulu liste (profil / eklenen / bağımlılık / elle), açma-kapatma (`.jar.disabled`), silme.
- **Paketler:** ortak çekirdek `services/packcore.py`; kaynaklar `modpack.py` (Modrinth), `curseforge.py`, `ftb.py`, `vulupacks.py`. `/modpacks` ile arama; yükleyici paketin tam sürümüyle kurulur; yalnızca istemci dosyaları atlanır; paralel doğrulamalı indirme; yasaklı yol/uzantı denetimi. Paket güncellemede önce fark gösterilir ve yedek alınır, kullanıcının değiştirdiği ayar dosyaları korunur, önceki sürüme dönülebilir. İndirilmesine izin verilmeyen dosyalar elle yüklenir ve doğrulanır.
- **Ayarlar:** port, RAM, Java, JVM, başlatma türü, jar/argüman dosyası; yaklaşık 25 doğrulamalı `server.properties` ayarı (panelin yönettiği anahtarlar hariç, ASCII dışı karakterler `\uXXXX` olarak yazılır); onaylı kalıcı silme (yalnızca `instances/<ad>`). Hepsi yalnızca sunucu kapalıyken.
- **Arayüz:** token/tema sistemi, bileşen makroları, statik dosyalara `?v=` ile önbellek tazeleme. Temalar: `vulu` (varsayılan; logodaki kömür siyahı / kahve / kum paleti, keskin köşeler), `light` (vulu'nun gündüz hali), `neon`, `violet`. Tema `localStorage`'da tutulur; `<html data-themes>` geçerli temaları taşır, kayıtlı tema silinmişse varsayılana dönülür. *Ayarlar → Görünüm*'deki önizlemeler kendi `data-theme` değişkenleriyle boyanır. Bootstrap durum renkleri (uyarı/hata/başarı) tema token'larına bağlıdır. İçerik `.page-wrap` ile en fazla 1280 px ve ortalı.
- **Güvenlik:** `LocalGuardMiddleware` (Host, Origin, Sec-Fetch-Site), güvenlik başlıkları, `/docs` kapalı, JVM argümanı ve Java yolu doğrulaması, her sunucuya rastgele RCON port/şifresi.

- **Dosya yöneticisi:** `services/files.py` — tüm yollar `safe_path` ile sunucu klasörüne kilitli (resolve + `is_relative_to`, dışarı işaret eden bağlantılar gizlenir), panel dosyaları salt okunur, 2 MB'a kadar metin düzenleme, 512 MB'a kadar yükleme, çalıştırılabilir uzantılar engelli; yazma yalnızca sunucu kapalıyken.
- **Yedekleme:** `services/backup.py` — `data/backups/<ad>/<ad>_<full|world>_<tarih>[_not].zip`, üst veri zip yorumunda; çalışırken `save-off` + `save-all flush` → zip → `save-on`; geri yüklemeden önce otomatik güvenlik yedeği, yol doğrulaması ve yalnızca panel yedeklerinin kabulü. Sunucu silinince yedekler korunur.

- **Dağıtım:** `baslat.bat` / `baslat.sh` yalnızca Python 3.11+'ı bulur (Windows'ta yoksa `winget` ile kurmayı önerir), gerisini `tools/launcher.py` (yalnızca standart kütüphane) yapar: `.venv` oluşturma, `requirements.txt` değiştiyse `pip --dry-run --report` ile paket sayısını öğrenip ilerleme çubuğuyla kurma, `.env` oluşturma, paneli `run.py --open` ile başlatma. Günlük çalıştırmada istek kayıtları kapalıdır (`log_level=warning`); `--dev` yeniden yüklemeyi ve ayrıntılı kayıtları açar. Release paketi `tools/build_release.py` ile üretilir, `panel-release.json` vulu anahtarıyla imzalanır ve GitHub release'ine elle eklenir (`data/`, `.env`, `.venv` pakete girmez). Linux'ta kalıcı kurulum: `app/deploy/` (systemd birimi, Caddyfile, `kur.sh`).
- **Çoklu dil:** `app/i18n/` — kaynak dil Türkçe; metinler kodda Türkçe yazılır, `en.json` Türkçe → İngilizce eşlemesidir (katalogda olmayan metin Türkçe kalır, eksik çeviri hiçbir şeyi bozmaz). Python ve Jinja'da `_t("… {ad} …", ad=…)` / `_(…)`, JavaScript'te `_t("…", {ad})`. Dil tarayıcıda `vulu_lang` çerezinde, panel genelinde `data/lang.txt`'de tutulur (konsol mesajları ve zamanlanmış işler bunu kullanır). Katalog yalnızca Türkçe dışı dillerde sayfaya gömülür. HTML içeren birkaç çeviri `|safe` ile basılır; bunlarda kullanıcı verisi yoktur.
- **Zamanlama:** `services/scheduler.py` + `schedules` tablosu — günlük saat ve gün seçimi (yerel saat), 15 sn'de bir denetim, aynı dilimde tek çalışma (`last_run`), yeniden başlatmada 30/15/10/5/3/2/1 dk geri sayım (`say`), yedekte `auto:zamanli` notu ve son N yedeği tutma (elle alınanlara dokunulmaz). Panel kapalıyken kaçırılan görevler sonradan çalışmaz. Sunucu silinince zamanlamaları da silinir.
- **Yeni sunucu sihirbazı:** `/instances/create` (boş / profil / modpack seçimi) → `/profiles` veya `/modpacks` (pencere içinde) → `/instances/new` iki adımlı form (yükleyici kartları + sürüm → ad/port/RAM/resim, gelişmiş ayarlar katlı). Pencere içindeki `data-modal` bağlantıları iç içe pencere açmaz, aynı pencerede ilerler. Profiller ve Modpack'ler sol menüden kaldırıldı.
- **Sunucu resmi:** `services/icons.py` — oluştururken seçilen resim tarayıcıda 64×64 PNG'ye kırpılır; sunucuda PNG imzası/IHDR/IEND doğrulanır; seçilmezse `static/img/default-icon.png` (vulu) yazılır. Simgesi olmayan sunucular arayüzde vulu logosuyla gösterilir.
- **Arayüz:** sunucu sayfasındaki sekmeler açılır pencerede (`?embed=1`, aynı kaynak iframe; `X-Frame-Options: SAMEORIGIN`), kayıtta pencere kapanır ve bildirim gösterilir; sunucu simgesi tarayıcıda 64×64 PNG'ye çevrilir, sunucu tarafında PNG imzası ve boyutu doğrulanır.

- **Ayarlar (sistem) sayfası:** `/settings` — disk kullanımı (sunucular, yedekler, Java, önbellek), kurulu Java'lar (boyut, kullanan sunucular; çalışan bir sunucu kullanıyorsa silme engellenir), eksik Java'lar, önbellek temizleme (yalnızca `data/cache/<tür>` dosyaları; indirme sürerken engellenir).
- **Sürüm yükseltme:** `services/upgrade.py` — yalnızca sunucu kapalıyken ve başka iş yokken; modpack sunucularında ve aynı/bilinmeyen sürümde engellenir. Akış: tam yedek (`auto:surum-oncesi`) → `.vulu-jar.json` ve eski jar silinir (yalnızca `jar` başlatma türünde) → `mc_version` ve (panel yönetiyorsa) `java_major` güncellenir → `.vulu-mods.json`'daki Modrinth modları yeni sürüme göre yeniden kurulur; elle eklenen modlar için uyarı verilir. Sürüm düşürme `confirm_downgrade` ister. Yükleyici bir sonraki başlatmada yeniden kurulur.
- **Vanilla:** `services/vanilla.py` — sunucu jar'ı Mojang sürüm verisinden (`downloads.server`), yalnızca Mojang alan adlarından HTTPS ile ve SHA-1 doğrulamasıyla indirilir; `data/cache/vanilla/` içinde önbelleklenir.
- **Bağımlılık denetimi:** `services/modcheck.py` — mod jar'larının üst verisi (`fabric.mod.json`, `quilt.mod.json`, `mods.toml`, `neoforge.mods.toml`, iç içe jar'lar dahil) yalnızca okunarak eksik zorunlu bağımlılıklar ve istemciye özel modlar bulunur; her başlatmada konsola, Modlar penceresinde ayrıntılı olarak gösterilir (eksik ada tıklayınca Modrinth'te aranır). Sürüm aralıkları denetlenmez; boyut/sayı sınırları zip bombalarına karşıdır.
- **Çökme analizcisi:** `services/crash.py` — sunucu çöktüğünde (ya da açılmadan kapandığında) konsolun son satırları ve bu çalıştırmada yazılan crash raporu okunur; Java sürümü, bellek, port, EULA, dünya kilidi/bozulması, eksik bağımlılık (Fabric/Forge/NeoForge), istemci modu, Mixin, çift mod, donma (watchdog) ve raporun şüphelendiği modlar için Türkçe neden + öneri konsola ve sunucu sayfasındaki karta yazılır.
- **Oyuncular:** `services/players.py` — beyaz liste, OP, yasak, atma ve beyaz liste anahtarı. Sunucu çalışıyorsa RCON komutu (anında geçerli), kapalıysa `whitelist.json`/`ops.json`/`banned-players.json` atomik düzenlenir; UUID `online-mode=true` ise Mojang'dan, değilse çevrimdışı kuralla (`OfflinePlayer:<ad>`, MD5/v3) hesaplanır. Ad `^[A-Za-z0-9_]{1,16}$` ile doğrulanır, yasak nedeni tek satıra indirgenir (komut enjeksiyonu yok).
- **Mod güncelleme denetleyicisi:** `services/modupdate.py` — klasördeki her jar'ın SHA-512'si Modrinth'e sorulur (`/version_files` + `/version_files/update`), böylece panelin kurduğu, modpack'ten gelen ve elle eklenen modlar birlikte denetlenir. Güncellemede istemci yalnızca dosya adı gönderir, adres/hash sunucuda yeniden alınır; yeni dosya yalnızca Modrinth CDN'inden SHA-512 ile indirilir; eski dosya `.vulu-old-mods/<tarih>/` klasörüne taşınır (son 3 saklanır), kapalı mod kapalı kalır. Beta/alfa sürümler varsayılan seçili değildir.
- **Panel ayarları:** `app/panel_settings.py` + `routers/panel.py` — adres (yalnızca bu bilgisayar / ev ağı), port, PaperMC iletişim bilgisi ve izinli alan adları panelden değiştirilir; `data/panel-settings.json` `.env`'in üzerine yazar. Ağ ayarı değişikliği mevcut parolayı ister. `run.py` artık gözetmen: paneli alt süreç olarak çalıştırır; panel "yeniden başlat" isteyince `data/restart.flag` yazar (sunucular ve playit açık kalır), gözetmen paneli yeni ayarlarla yeniden açar.
- **Giriş:** `app/auth.py` — `hashlib.scrypt` (n=2^15) ile parola, 256 bit rastgele oturum belirteci (veritabanında SHA-256'sı), HttpOnly + SameSite=Strict çerez (HTTPS'te Secure), 12 saat / "beni hatırla" ile 30 gün kayan süre; IP ve kullanıcı adı başına 5 hatadan sonra artan bekleme; ilk hesap konsolda/`data/setup-code.txt`'de görünen tek kullanımlık kodla. `AuthMiddleware` sayfaları `/login`'e yönlendirir, API'ye 401, WebSocket'e kapatma döner; `LocalGuardMiddleware` dışta çalışır (Host/Origin). `PANEL_HOST=0.0.0.0` iken yalnızca özel ağ IP'leri Host olarak kabul edilir. Parola değişince diğer oturumlar kapanır.
- **playit.gg:** `services/playit.py` — resmi playit programının hizmet kurmadan çalışan 0.17.1 sürümü GitHub'dan indirilir ve sabit SHA-256 ile doğrulanır (her başlatmada yeniden); bağlama `/claim/setup` + `/claim/exchange` ile (kullanıcı `playit.gg/claim/<kod>` adresinde onaylar), anahtar `data/playit/secret.txt` içinde tutulur ve tarayıcıya gönderilmez; program panelin alt süreci olarak çalışır, çökerse yeniden başlatılır. Tüneller `/agents/rundata` ile okunup yerel port eşleşmesiyle sunucuya bağlanır; "İnternete aç" `/tunnels/create` (Minecraft Java, 127.0.0.1:<port>) dener, olmazsa site üzerinden elle oluşturma tarif edilir. Yalnızca Minecraft portu açılır; açmadan önce beyaz liste/online-mode uyarısı verilir.
- **Başlatma güvenceleri:** Java her zaman ekransız modda başlar (mod kodu pencere ya da tarayıcı açamaz; ek argümanlarla kapatılamaz); başlatmadan önce boş RAM denetlenir; panelin yönettiği Java, Minecraft sürümünün istediğinden eskiyse otomatik yükseltilir; bellek yetmezliği ve uyumsuz Java çökmelerinde konsola Türkçe neden yazılır.
- **Yedek otomatik temizleme:** sunucu başına `backup_limit`; her yeni yedekten sonra en eski yedekler silinir (yeni alınan korunur). Yedekler oluşturulma zamanına göre sıralanır (aynı saniyede alınanlar dosya zamanına göre).

## 3. Tasarım notları ve alınan dersler

| Konu | Karar / gerekçe |
|---|---|
| Süreç yönetimi | `asyncio.create_subprocess_exec`, Windows'ta `uvicorn --reload` ile `NotImplementedError` verir → `Popen` + okuyucu thread (şimdi koşucu süreçte). |
| Koşucu süreç | Panelin alt süreci olsaydı panelle birlikte ölürdü → kısa ömürlü bir ara süreçle başlatılır. systemd varsayılanı bütün süreçleri kapatır → birimde `KillMode=process`. |
| Yeniden yükleme | Minecraft'ın yazdığı dosyalar paneli sürekli yeniden başlatırdı → `run.py` yalnızca `app/` klasörünü izler. |
| Origin denetimi | `Referrer-Policy: no-referrer`, tarayıcıyı form POST'unda `Origin: null` göndermeye zorlar → politika `same-origin` yapıldı; `null` yalnızca `Sec-Fetch-Site: same-origin` ile kabul edilir. |
| Aikar bayrakları | `-XX:+UnlockExperimentalVMOptions`, deneysel bayraklardan **önce** gelmelidir (gerçek JVM ile doğrulandı). |
| RAM göstergesi | Süreç belleği (heap + JVM payı) gösterilir; `-Xmx` yalnızca heap'i sınırlar, bu yüzden ikisi ayrı yazılır. |
| TPS ayrıştırma | Bazı yükleyiciler yerel ayara göre `20,000 TPS` yazar (ondalık virgül) → ayrıştırıcı bunu tanır. |
| Statik dosyalar | Boyut gibi kritik stiller yalnızca CSS'e bağlı bırakılmaz; dosyalara değişme zamanı `?v=` olarak eklenir. |
| `.mrpack` dosya boyutu | Paket indeksindeki `fileSize` hatalı olabilir; **içeriği SHA-512 doğrular**, boyut yalnızca bilgidir. |
| Modpack yükleyicisi | Modpack'in istediği **tam** yükleyici sürümü kurulur (Fabric/Forge/NeoForge sürüm sabitleme). |
| Kurucular | Forge/NeoForge kurucusu üçüncü taraf koddur; yalnızca resmi Maven'den ve sağlama toplamı doğrulanarak çalıştırılır. |
| Router sırası | Genel `/api/instances/{id}/{action}` rotası 3 parçalı adresleri yuttuğu için `settings` router'ı `instances`'tan **önce** eklenir (`main.py`'de notludur). |
| Yeniden başlatma yarışı | Süreç bittikten hemen sonra durum bir an "durduruluyor" kalıyordu ve yeniden başlatma "zaten çalışıyor" hatası veriyordu → `restart` durumun "durdu" olmasını bekler. |
| Güvenli silme | Silmeden önce klasörün `instances/<ad>` doğrudan alt klasörü olduğu doğrulanır; veritabanındaki yol bozulsa bile proje kökü silinmez. |
| Test yaklaşımı | Dış servisler (Mojang, Adoptium, PaperMC, Fabric, Maven, Modrinth) sahte sunucularla test edilir; yine de gerçek ağ denemesi gerekir. |

## 4. Mimari

    app/
      main.py  config.py  db.py  ui.py  templating.py  security.py
      routers/   instances settings files backups schedules system console java paper loader stats profiles mods modpacks
      services/  container (servis bağlantısı)
                 launcher (Java → modpack → yükleyici → modlar → başlat)
                 jobs download minecraft java_manager paper fabric forge modrinth modpack
                 jvm profiles properties propschema files backup scheduler system rcon stats process/{base,subprocess_backend,hosted,runner}
      deploy/    Linux hizmeti ve HTTPS
    profiles/   runtimes/   instances/   data/

Başlatma akışı (`InstanceLauncher`): Java → (modpack paketi indir/oku → tam yükleyici sürümü) → yükleyici jar/kurucu → modpack dosyaları → profil modları → `server.properties` (port + RCON) → başlat.

### Veri modeli (`instances`)

`id, name, path, port, java_path, jar_file, mc_version, loader, java_major, launch_type, args_file, jvm_preset, jvm_args, ram_mb, rcon_port, rcon_password, profile_id, modpack_slug, modpack_version, status, created_at`

Sunucu klasöründeki panel dosyaları: `.vulu-jar.json` (yükleyici), `.vulu-mods.json` (modlar), `.vulu-modpack.json` (modpack), `user_jvm_args.txt` (`args-file` modunda her başlatmada yazılır).

### API özeti

    Sayfalar  /  /instances/new  /instances/{id}  /instances/{id}/mods
              /instances/{id}/settings  /instances/{id}/properties  /profiles  /modpacks
    Sunucu    POST /instances · /api/instances/{id}/start|stop|restart|kill
              /paper/update · /mods/update
    Konsol    WS /ws/instances/{id}/console        İş ilerlemesi  WS /ws/jobs/{id}
    İzleme    GET /api/stats · /api/instances/{id}/stats
    Katalog   GET /api/minecraft/versions[?loader=] · /api/java/resolve · /api/loader/resolve
              POST /api/loader/download · /api/java/install
    Modlar    GET /api/instances/{id}/mods/search|installed · POST .../mods/add|toggle|remove
    Modpack   GET /api/modpacks/search
    Ayarlar   POST /api/instances/{id}/settings · /properties · /destroy   (yalnızca sunucu kapalıyken)
    Dosyalar  GET  /api/instances/{id}/files/list|read|download · POST .../files/write|mkdir|rename|delete|upload
    Yedekler  GET  /backups · /api/instances/{id}/backups/list|download · POST .../backups/create|restore|delete

## 5. Bilinen eksikler ve açık işler

- [~] **Forge kurucusu:** 1.20.1 ile gerçek ortamda çalıştı. Forge Maven'in sağlama dosyası adresi (`.sha1`) bulunamazsa doğrulama atlanır.
- [~] **Paper eklenti araması:** Modrinth'in eklentileri `project_type` olarak nasıl etiketlediği canlıda doğrulanmadı.
- [~] **NeoForge yıl bazlı sürümler (26.x):** Minecraft sürümü eşleştirmesi tahminidir.
- [~] **Modrinth dışı modlar:** bazı modpack'ler Modrinth'te bulunmayan modlar için oyuncuya indirme penceresi açan yardımcı modlar içerir. Sunucular ekransız (`-Djava.awt.headless=true`) çalıştığı için pencere açılmaz, ancak bu modlar eksik kalır; eksikler başlatmada bağımlılık denetimiyle tespit edilip gösterilir.
- [ ] Paket sunucularında Minecraft sürümünü paket belirler; elle eklenen modlar sürüm değişiminde güncellenmez.
- [ ] Profile bağlı olmayan sunucularda profil mod listesi yok (mod tarayıcıyla eklenebilir).
- [~] **CurseForge:** istekler vulu hesap sunucusu üzerinden gider; panelin bir vulu hesabına bağlı olması gerekir.

## 6. Planlanan işler

**Yakın dönem**
- Gerçek ortam denemeleri: Linux hizmeti ve HTTPS, CurseForge, oyuncu yönetimi, çökme analizcisi, playit.gg
- Android telefonda çalıştırma (Termux)

**Orta dönem**
- Chunky ön üretim düğmesi, port erişim testi
- Yeni diller (yalnızca bir çeviri dosyası gerekir)
