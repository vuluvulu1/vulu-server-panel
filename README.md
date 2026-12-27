<p align="center">
  <img src="app/static/img/vl.svg" alt="vulu panel" width="112">
</p>

<h1 align="center">vulu Server Panel</h1>

<p align="center">
  Minecraft sunucularını tarayıcıdan kur, yönet ve izle.<br>
  <sub>Self-hosted Minecraft server panel · Türkçe / English</sub>
</p>

<p align="center">
  <a href="https://github.com/vuluvulu1/vulu-server-panel/releases/latest"><img src="https://img.shields.io/github/v/release/vuluvulu1/vulu-server-panel?label=s%C3%BCr%C3%BCm&color=c9a992&labelColor=1a1410" alt="Sürüm"></a>
  <a href="https://github.com/vuluvulu1/vulu-server-panel/releases"><img src="https://img.shields.io/github/downloads/vuluvulu1/vulu-server-panel/total?label=indirme&color=9c704c&labelColor=1a1410" alt="İndirme"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/lisans-AGPL--3.0-654127?labelColor=1a1410" alt="Lisans: AGPL-3.0"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-c9a992?logo=python&logoColor=white&labelColor=1a1410" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-654127?labelColor=1a1410" alt="Windows, Linux, macOS">
</p>

<p align="center">
  <a href="https://github.com/vuluvulu1/vulu-server-panel/releases/latest"><b>⬇ İndir</b></a> ·
  <a href="#kurulum">Kurulum</a> ·
  <a href="#özellikler">Özellikler</a> ·
  <a href="roadmap.md">Yol haritası</a>
</p>

---

**vulu Server Panel**, Minecraft sunucularını tek bir web arayüzünden kurmak, yönetmek ve izlemek için geliştirilen açık kaynaklı bir kontrol panelidir. Odak noktası **modlu sunucu kurulumunu kolaylaştırmaktır**: Java, sunucu jar'ı ve yükleyici (Paper / Fabric / Forge / NeoForge) otomatik bulunup kurulur; Modrinth ve CurseForge'dan mod, Modrinth, CurseForge ve FTB'den modpack tek tıkla kurulur.

> *English summary:* A self-hosted web panel for creating and managing Minecraft servers. It auto-installs Java and Paper/Fabric/Forge/NeoForge, installs mods from Modrinth and CurseForge and modpacks from Modrinth, CurseForge and FTB, and shows live console, CPU/RAM, players and TPS. Servers keep running while the panel restarts; user accounts have administrator, operator and viewer roles. FastAPI + Jinja2 + vanilla JS. The interface is available in Turkish and English (switch under Settings → Appearance, or on the sign-in page). Licensed under AGPL-3.0; the "vulu" name and VL logo are not covered by the license.

> **Durum:** Aktif geliştirme aşamasında (erken sürüm). Panel girişle korunur ve varsayılan olarak yalnızca bu bilgisayardan (`127.0.0.1`) açılır; istenirse aynı ev ağındaki cihazlara ya da bir Linux sunucusunda [HTTPS ile internete](#linux-sunucusunda-vds-kalıcı-kurulum-ve-https) açılabilir.

*Bu proje Mojang Studios, Microsoft, Modrinth, CurseForge, FTB, PaperMC, FabricMC, Minecraft Forge veya NeoForge ile bağlantılı değildir; yalnızca bu hizmetlerin herkese açık API'lerini kullanır.*

## Özellikler

- **Sunucu yönetimi:** oluşturma, başlatma, durdurma, yeniden başlatma, zorla kapatma; canlı konsol ve komut gönderme.
- **İzleme:** CPU/RAM, oyuncu listesi, TPS, çalışma süresi ve canlı grafikler.
- **Otomatik kurulum:** Java (Eclipse Temurin JRE), Paper, Fabric, Forge ve NeoForge; yüzdeli ilerleme çubuğu ve sağlama toplamı doğrulamasıyla.
- **Profiller:** `profiles/*.json` ile hazır ayar şablonları (JVM ayarı, RAM, `server.properties`, mod listesi); tek tıkla önceden doldurulmuş sunucu formu.
- **Mod tarayıcı:** Modrinth ve CurseForge'da arama, bağımlılıklarıyla tek tıkla kurulum; kendi `.jar` dosyanı sürükleyip bırakma; kurulu modları arama, tek tek ya da toplu açma/kapatma/silme. (CurseForge araması için panelin bir vulu hesabına bağlı olması gerekir.)
- **Modpack'ler:** Modrinth, CurseForge ve FTB paketlerinden sunucu kurulumu; yalnızca istemci dosyaları otomatik atlanır. Yapımcısının başka programların indirmesine izin vermediği modlar için bağlantı gösterilir, indirdiğin dosyayı panel tanıyıp yerine koyar. Paket sunucu silinmeden yeni sürüme geçirilebilir: önce değişiklikler gösterilir, yedek alınır, değiştirdiğin ayar dosyaları korunur ve istenirse önceki sürüme dönülür.
- **Ayarlar:** port, RAM, Java ve JVM ayarları; açıklamalı `server.properties` formu; onaylı kalıcı silme.
- **Dosya yöneticisi:** sunucu klasörünü gezme, metin dosyalarını düzenleme, yükleme/indirme, yeniden adlandırma, silme.
- **Yedekleme:** tam ya da yalnızca dünya yedeği (sunucu çalışırken de), indirme, geri yükleme (öncesinde otomatik güvenlik yedeği).
- **Zamanlama:** belirli gün ve saatlerde otomatik yeniden başlatma (oyunculara sohbetten geri sayımla) ve otomatik yedek (saklama sınırıyla).
- **Sunucu simgesi:** panelden resim yükleyerek `server-icon.png` (64×64) ayarlama.
- **Minecraft sürümünü ve yükleyiciyi değiştirme:** sunucu *Ayarlar* penceresinden yeni sürüm ya da yükleyici seçilir; önce otomatik tam yedek alınır, gereken Java yeniden seçilir, panelden kurulan modlar yeni sürüme uygun olanlarla değiştirilir. Sürüm düşürme ayrıca onay ister.
- **Sunucu kopyalama:** aynı mod ve ayarlarla ikinci bir sunucu; örneğin bir güncellemeyi önce kopyada denemek için.
- **Bağımsız sunucular:** panel yeniden başlasa, güncellense ya da çökse bile Minecraft sunucuları açık kalır; panel açılınca yeniden bağlanır. İstenirse panel tamamen kapatıldığında da çalışmaya devam ederler (*Ayarlar → Panel ayarları*).
- **Kullanıcılar ve roller:** Yönetici (her şey), Operatör (başlatma/durdurma, konsol, oyuncular, yedek alma) ve Gözlemci (yalnızca bakar); her kullanıcıya yalnızca seçilen sunucular gösterilebilir.
- **Oyuncular:** beyaz liste, OP, yasak ve atma; sunucu açıkken anında (RCON), kapalıyken dosyalar düzenlenerek.
- **Mod yardımcıları:** eksik mod bağımlılıklarının ve sunucuda gereksiz istemci modlarının tespiti; Modrinth'teki modlar için ve CurseForge'daki modlar için güncelleme denetimi, tek tıkla güncelleme ve geri alma.
- **Çökme analizi:** sunucu çöktüğünde konsol ve crash raporu incelenip neden ve öneri seçilen dilde gösterilir (Java sürümü, bellek, port, eksik mod, istemci modu vb.); soruna yol açan mod oradan tek tıkla kapatılabilir.
- **vulu Packs:** vulu Launcher'dan paylaşılan paketlerden tek tıkla sunucu; sürüm, yükleyici, modlar ve ayar dosyaları (config, KubeJS…) paketten gelir, yalnızca oyuncuda çalışan modlar/kaynak paketleri/shaderlar atlanır. Paket güncellenince sunucu sayfasından tek tıkla güncellenir. Panel vulu hesabına bir kez bağlanır; şifre saklanmaz.
- **vulu Launcher'a özel sunucu:** isteğe bağlı bir anahtarla sunucuya yalnızca vulu Launcher'dan vulu hesabıyla girilebilir; oyuncular vulu hesap sunucusundan doğrulanır (kimse başkasının adıyla giremez) ve vulu skinleri görünür. Panel authlib-injector'ı resmi adresinden indirip doğrular.
- **Kendini güncelleme:** panel GitHub'daki son sürümü denetler; *Ayarlar → Güncelleme*'den tek tıkla ya da otomatik güncellenir; çalışan sunucular açık kalır. Yalnızca vulu imzalı sürümler kurulur; sunucular, dünyalar, yedekler ve ayarlar etkilenmez. Git ile kurulmuş kopyalar `git pull` ile güncellenir.
- **playit.gg ile internete açma:** port yönlendirmesi gerekmeden sunucuyu arkadaşlarına açma; panel resmi playit programını indirir, doğrular ve çalıştırır, herkese açık adresi kopyalanabilir şekilde gösterir.
- **Bakım:** disk kullanımı özeti, kurulu Java sürümlerini görme/kurma/silme, indirme önbelleğini temizleme; yedeklerde isteğe bağlı otomatik temizleme (en fazla N yedek).
- **Arayüz:** adım adım yeni sunucu sihirbazı (boş / profilden / modpack'ten → yükleyici ve sürüm → ayarlar), sunucu resmi seçimi (seçilmezse vulu simgesi; oyundaki sunucu listesinde de görünür), açılır pencereler, kart görünümlü yedek özeti, telefona uygun düzen.
- **Temalar:** varsayılan **vulu** (logodaki kahve/kum paleti) ile **Launcher** (vulu Launcher'ın gri ve turuncusu), **Açık**, **Neon** ve **Violet**; *Ayarlar → Görünüm*'den önizlemeli seçim. Yeni tema eklemek tek bir `.css` dosyasıdır.
- **Dil:** Türkçe (varsayılan) ve İngilizce. *Ayarlar → Görünüm*'den ya da giriş ekranından değiştirilir; konsol mesajları ve hata metinleri de seçilen dilde gelir.

## Gereksinimler

- Python 3.11 veya üstü (Windows'ta yoksa `baslat.bat` kurmayı önerir)
- İnternet bağlantısı (Java, sunucu jar'ları ve modlar ilk kullanımda indirilir)
- Windows, Linux veya macOS (geliştirme ve testler ağırlıklı olarak Windows üzerinde yapılmaktadır)

## Kurulum

**Kolay yol**

1. [Releases](https://github.com/vuluvulu1/vulu-server-panel/releases) sayfasından son sürümün **`vulu-panel-vX.Y.Z.zip`** dosyasını indirip bir klasöre çıkar (*Source code* dosyaları geliştiriciler içindir).
2. **Windows:** `baslat.bat` dosyasına çift tıkla.
   **Linux / macOS:** klasörde bir terminal açıp `bash baslat.sh` yaz.
3. İlk açılışta başlatıcı gerekli her şeyi kendisi kurar (birkaç dakika sürebilir), ardından panel tarayıcıda açılır. Sonraki açılışlar birkaç saniye sürer.

Başlatıcı penceresi açık kaldığı sürece panel çalışır (*Panel kapanınca sunucular açık kalsın* ayarı açıksa Minecraft sunucuları pencere kapansa da çalışmaya devam eder); kapatmak için pencerede **Ctrl+C**'ye bas. Python bulunamazsa başlatıcı ne yapılacağını söyler; Windows'ta tek tuşla kurmayı önerir.

### Linux sunucusunda (VDS) kalıcı kurulum ve HTTPS

Paneli arka planda çalışan bir hizmet olarak kurar; bilgisayar açılınca kendiliğinden başlar, Minecraft sunucuları panelden bağımsız çalışır:

    sudo bash app/deploy/kur.sh

Panele alan adınla ve HTTPS ile girmek için önce alan adını (DNS A kaydı) sunucunun IP adresine yönlendir, 80 ve 443 portlarını aç, sonra:

    sudo bash app/deploy/kur.sh panel.alanadin.com

Betik panelin kendi Python ortamını kurar, `vulu-panel` adlı systemd hizmetini oluşturur ve panel klasörünün sahibiyle çalıştırır (klasör root'a aitse ayrı bir kullanıcı açar). Alan adı verilirse [Caddy](https://caddyserver.com) kurup sertifikayı otomatik alır; panel yalnızca `127.0.0.1`'i dinler, dışarıya yalnızca Caddy açılır. Aynı komutu yeniden çalıştırmak güvenlidir.

Durum: `systemctl status vulu-panel` · Çıktı: `journalctl -u vulu-panel -f` · Kaldırma: `sudo systemctl disable --now vulu-panel` ve `/etc/systemd/system/vulu-panel.service` dosyasını sil.

Kendi hizmet dosyanı kullanıyorsan `KillMode=process` ve `Environment=VULU_KEEP_SERVERS=1` satırlarını ekle; yoksa hizmet yeniden başlatılınca Minecraft sunucuları da kapanır. Örnekler: [`app/deploy/`](app/deploy).

### Elle kurulum (geliştiriciler için)

Windows / PowerShell:

    git clone https://github.com/vuluvulu1/vulu-server-panel.git
    cd vulu-server-panel
    py -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    copy .env.example .env
    python run.py --dev

Linux / macOS:

    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    cp .env.example .env
    python run.py --dev

`--dev`, `app/` klasöründeki kod değiştikçe paneli kendiliğinden yeniden yükler; günlük kullanımda gerekmez. `--open` panel hazır olunca tarayıcıyı açar.

Panel varsayılan olarak http://127.0.0.1:8000 adresinde açılır. İlk açılışta yönetici hesabı oluşturulur: konsolda (ve `data/setup-code.txt` dosyasında) görünen **kurulum kodunu** kurulum sayfasına gir, kullanıcı adı ve parolanı belirle.

> `uvicorn ... --reload` yerine **`python run.py --dev`** kullanılmalıdır. Minecraft `instances/` klasörüne sürekli dosya yazdığı için tüm klasörü izleyen bir yeniden yükleyici paneli gereksiz yere yeniden başlatır; `run.py --dev` yalnızca `app/` klasörünü izler.

### Yapılandırma

Adres, port, iletişim bilgisi ve alan adları panelden de değiştirilebilir: *Ayarlar → Panel ayarları* (kayıt `data/panel-settings.json`, `.env`'deki değerlerin yerine geçer; ağ ayarları parola onayı ister, *Paneli yeniden başlat* düğmesiyle uygulanır). `.env` dosyasını doldurmak zorunlu değildir; yalnızca ilk değerler için kullanılır:

| Değişken | Açıklama |
|---|---|
| `PANEL_CONTACT` | İsteğe bağlı. PaperMC ve Modrinth'e istek başlığında iletişim bilgisi olarak gönderilir; boşsa projenin GitHub adresi kullanılır. |
| `PANEL_HOST` / `PANEL_PORT` | Dinlenen adres ve port (varsayılan `127.0.0.1:8000`). Aynı Wi-Fi'deki cihazlardan (ör. telefon) yönetmek için `PANEL_HOST=0.0.0.0`; bu durumda yalnızca özel ağ adresleriyle (192.168.x.x vb.) girilebilir. |
| `PANEL_ALLOWED_HOSTS` | Panele hangi alan adlarıyla erişilebileceği (virgülle ayrılmış). Yerelde boş bırakılır. |

## Hızlı başlangıç

1. **Boş sunucu:** *Sunucular → Yeni sunucu → Boş sunucu* → yükleyiciyi ve Minecraft sürümünü seçin → *Devam* → ad, port, RAM ve isteğe bağlı sunucu resmi → *Oluştur* → *Başlat*. Java ve sunucu jar'ı (Vanilla dahil) ilk başlatmada otomatik indirilir ve doğrulanır.
2. **Profille:** *Yeni sunucu → Profilden* → bir profil seçin. Form profildeki değerlerle dolar; profildeki modlar ilk başlatmada kurulur.
3. **Modpack ile:** *Yeni sunucu → Modpack'ten* → kaynağı (Modrinth, CurseForge, FTB) seçip arayın → *Oluştur* → *Başlat*. Yükleyici, sürüm, modlar ve ayarlar paketten gelir.
4. **Mod eklemek için:** sunucu sayfasında *"Modlar"* → arayın → *Kur* (sunucu kapalıyken; sonra başlatın).
5. **Ayarlar:** sunucu sayfasında *"Ayarlar"* (port, RAM, Java, JVM) ve *"server.properties"* (zorluk, görüş mesafesi, whitelist…). Değişiklikler sunucu kapalıyken kaydedilir ve yeniden başlatınca geçerli olur.
6. **Dosyalar ve yedekler:** sunucu sayfasında *"Dosyalar"* ve *"Yedekler"*. Yedekler `data/backups/<sunucu>/` altında `.zip` olarak tutulur.
7. **Sürüm değiştirmek için:** *Ayarlar → Minecraft sürümü ve yükleyici* → sürümü seçin → değiştirin (sunucu kapalıyken). İşlem öncesi otomatik yedek alınır.
8. **Silmek için:** *Ayarlar* sayfasının altındaki *"Tehlikeli bölge"* (dünya dahil kalıcı siler; onay için sunucu adı yazılır).

Sunucu oluştururken *Minecraft EULA* kutusu işaretlenirse panel `eula.txt` dosyasını sizin adınıza `eula=true` olarak yazar; bu kutuyu işaretlemeden önce [EULA](https://aka.ms/MinecraftEULA)'yı okuyun.

### Profil biçimi

`profiles/` klasörüne eklenen her `.json` dosyası bir profildir:

    {
      "id": "fabric-temel",
      "name": "Fabric Temel",
      "description": "Hafif modlar için temiz bir başlangıç.",
      "mc_version": "latest",
      "loader": "fabric",
      "jvm_preset": "aikar",
      "default_ram_gb": 4,
      "server_properties": { "view-distance": 8 },
      "mods": ["fabric-api", "lithium", "ferrite-core"]
    }

`mods`, Modrinth proje adresindeki adlardır. `mc_version: "latest"` en yeni sürümü seçer. Panelin kendisinin yönettiği anahtarlar (`server-port`, `rcon.*` vb.) profillerde kullanılamaz. Hatalı profil dosyaları `/profiles` sayfasında hata mesajıyla gösterilir.

## Güvenlik

Panel, çalıştığı bilgisayarda süreç başlatıp dosya yazdığı için güvenlik baştan düşünülmüştür:

- **Giriş:** kullanıcı hesapları ve roller (yetki her istekte sunucuda denetlenir; yönetici olmayanlara yalnızca açıkça izin verilen adresler açıktır); parolalar `scrypt` ile saklanır, oturum belirteçlerinin yalnızca özeti tutulur, çerez HttpOnly + SameSite=Strict; art arda hatalı girişte artan bekleme. İlk hesap yalnızca konsolda görünen tek kullanımlık kurulum koduyla oluşturulabilir.
- Varsayılan olarak yalnızca `127.0.0.1`'e bağlanır; *Ayarlar → Panel ayarları → Ev ağı* (ya da `PANEL_HOST=0.0.0.0`) ile ev ağına açılabilir. Panelin kendisi şifresiz (HTTP) konuşur; **internete yalnızca önünde HTTPS varken açın** (yukarıdaki Linux kurulumu bunu yapar). Minecraft sunucusunu internete açmak için playit.gg entegrasyonunu kullanın.
- Tarayıcı kaynaklı saldırılara karşı Host/Origin/Sec-Fetch-Site denetimi (cross-site istekler, WebSocket ve DNS rebinding engellenir), clickjacking koruması; `/docs` kapalıdır.
- JVM argümanları beyaz listeyle doğrulanır (`-XX:OnError`, `-javaagent` gibi komut çalıştırabilenler yasaktır); özel Java yolu yalnızca `java`/`java.exe` olabilir. Panel hiçbir `run.bat` / `run.sh` çalıştırmaz.
- İndirilen her şey (Java, sunucu jar'ları, kurucular, modlar, modpack dosyaları) resmi adreslerden alınır ve SHA-256/SHA-512 ile doğrulanır; arşivlerde yol kaçışı engellenir.
- Modpack'lerde tehlikeli yollar (`../`, mutlak yol) ve çalıştırılabilir uzantılar (`.exe`, `.bat`, `.sh`, `.dll` vb.) atlanır; `eula.txt`'ye dokunulmaz.
- Arama sonuçları sayfaya düz metin olarak basılır; ikonlar yalnızca paket kaynaklarının resmi adreslerinden gösterilir.
- Dosya yöneticisi sunucu klasörüne kilitlidir (`..`, mutlak yol ve dışarı işaret eden bağlantılar engellenir); panelin kendi dosyaları salt okunurdur; `.exe`, `.bat`, `.sh` gibi çalıştırılabilir dosyalar yüklenemez. Yazma işlemleri yalnızca sunucu kapalıyken yapılır.
- Yedek geri yüklemede güvensiz yollar reddedilir ve yalnızca panelin oluşturduğu yedekler kabul edilir.
- Sunucular ekransız (headless) Java ile çalışır: mod ya da modpack kodu masaüstünde pencere veya tarayıcı açamaz.
- Ayar kaydetme, `server.properties` ve silme yalnızca sunucu kapalıyken çalışır. Silme yalnızca `instances/<ad>` klasörünü siler (konum doğrulanır).
- **Unutulan parola:** panel klasöründe `.venv\Scripts\python -m app.reset_password` (Linux: `.venv/bin/python -m app.reset_password`).
- **RCON:** Minecraft, RCON'u tüm ağ arayüzlerinde dinler. Panel her sunucuya rastgele port ve şifre verir; güvenlik duvarı sorarsa **genel ağa izin vermeyin** ve bu portu yönlendirmeyin.

Bir güvenlik açığı bulursanız lütfen herkese açık bir *issue* yerine depo sahibine özel olarak bildirin (GitHub'daki *Security → Report a vulnerability* ya da profildeki iletişim bilgisi).

## Durum ve yol haritası

Ayrıntılı plan, tasarım notları ve açık işler: [`roadmap.md`](roadmap.md)

**Tamamlananlar**
- [x] Süreç yönetimi, canlı konsol, çökme tespiti
- [x] İzleme: CPU/RAM, oyuncu, TPS, grafikler
- [x] Java, Paper, Fabric, Forge, NeoForge otomatik kurulumu
- [x] Profiller, Modrinth mod kurulumu, mod tarayıcı, `.mrpack` içe aktarma
- [x] Sunucu ayarları, `server.properties` formu, güvenli silme
- [x] Dosya yöneticisi, yedekleme ve geri yükleme
- [x] Zamanlanmış yeniden başlatma/yedek, yedek saklama sınırı, sunucu simgesi, açılır pencere arayüzü
- [x] Arayüz yenilemesi: yeni sunucu sihirbazı, vulu teması ve logo, Ayarlar'da tema seçimi, panel ayarları
- [x] Ayarlar sayfası: disk kullanımı, Java yönetimi, önbellek temizleme
- [x] Minecraft sürüm yükseltme/düşürme (otomatik yedekle)
- [x] Eksik bağımlılık tespiti, çökme analizcisi, oyuncu yönetimi, mod güncelleme denetleyicisi
- [x] playit.gg entegrasyonu (gerçek ortamda doğrulama bekliyor)
- [x] Güvenlik katmanı (Host/Origin denetimi, girdi ve indirme doğrulaması)
- [x] Giriş sistemi ve ev ağından erişim
- [x] İngilizce arayüz ve çoklu dil altyapısı
- [x] Çift tıkla başlatıcılar (`baslat.bat` / `baslat.sh`) ve GitHub release paketi
- [x] CurseForge ve FTB paketleri, paket sürümü güncelleme ve geri alma, CurseForge mod araması
- [x] Panelden bağımsız sunucular, `systemd` hizmeti, HTTPS kurulumu
- [x] Kullanıcılar ve roller, sunucu kopyalama, yükleyici değiştirme
- [x] Otomatik testler (`tests/`) ve CI

**Planlananlar**
- [ ] Dünyayı önceden üretme (Chunky) düğmesi

## Proje yapısı

    baslat.bat / baslat.sh # çift tıkla başlatıcılar (kurulum + başlatma)
    tools/launcher.py      # başlatıcıların asıl işi: sanal ortam, paket kurulumu (ilerleme çubuğuyla)
    tools/build_release.py # release paketi (dist/vulu-panel-v<sürüm>.zip)
    .github/workflows/     # testler (Windows ve Linux)
    tests/                 # otomatik testler: python -m pytest tests
    run.py                 # python run.py [--dev] [--open]
    profiles/              # profil şablonları (.json)
    roadmap.md             # yol haritası ve tasarım notları
    app/
      main.py  config.py  db.py  ui.py  templating.py  security.py  auth.py  permissions.py  reset_password.py
      deploy/              # Linux hizmeti ve HTTPS kurulumu
      routers/             # instances, settings, files, backups, schedules, system, console, java, paper, loader,
                           # stats, profiles, mods, modpacks, packs, vulupacks, users
      services/            # process/ (süreç yönetimi), launcher, jobs, download,
                           # minecraft, java_manager, paper, fabric, forge,
                           # jvm, modrinth, curseforge, ftb, modpack, packs, profiles, rcon, stats,
                           # properties, propschema, files, backup, scheduler, system
      templates/  static/  # arayüz (css/themes, js, vendor/)
    data/                  # panel.db ve önbellekler       (git'e girmez)
    instances/             # sunucu klasörleri             (git'e girmez)
    runtimes/              # indirilen Java'lar            (git'e girmez)

**Teknoloji:** Python, FastAPI, Jinja2, Bootstrap 5, düz JavaScript, SQLite, `httpx`, `psutil`, Chart.js.

## Arayüzü özelleştirme

| Yapılmak istenen | Bakılacak yer |
|---|---|
| Renkleri değiştirmek | `app/static/css/themes/<tema>.css` (varsayılan: `vulu.css`) |
| Yeni tema eklemek | `themes/` altına yeni bir `.css` dosyası (ilk satır: `/* name: Ad \| mode: dark */`) |
| Köşe yuvarlaklığı, font, boşluk | `app/static/css/tokens.css` |
| Bileşen görünümü (kart, buton…) | `app/static/css/components.css` |
| Bileşen HTML'i (kart, rozet, kutucuk…) | `app/templates/components/ui.html` |
| Menüye sayfa eklemek, marka adı, varsayılan tema | `app/ui.py` |
| Logo ve varsayılan sunucu simgesi | `app/static/img/vl.svg`, `app/static/img/default-icon.png` (64×64 PNG) |
| Genel yerleşim | `app/templates/base.html` ve `partials/` |
| Kişisel ince ayar | `app/static/css/custom.css` |
| Çeviriyi düzeltmek, yeni dil eklemek | `app/i18n/<dil>.json` (anahtar: Türkçe metin, değer: çeviri) ve `app/i18n/__init__.py` içindeki `LANGS` |

Kural: `components.css` içinde sabit renk yazılmaz, yalnızca `var(--...)` kullanılır. Hazır temalar: **vulu** (varsayılan), **Launcher**, **Açık**, **Neon**, **Violet**. Tema seçimi *Ayarlar → Görünüm*'den yapılır ve tarayıcıda saklanır.

## Bilinen kısıtlar

- Varsayılan olarak panel kapatılınca sunucular da kapanır (`stop` komutuyla düzgünce durdurulur); açık kalmaları için *Ayarlar → Panel ayarları*'ndaki seçeneği aç. Panel yeniden başlar ya da güncellenirken sunucular her durumda açık kalır.
- Geliştirme modunda (`python run.py --dev`) `app/` içindeki bir Python dosyası değiştirilirse panel yeniden başlar; çalışan sunucular açık kalır.
- Paketten kurulan sunucularda Minecraft sürümünü ve yükleyiciyi paket belirler. Elle eklenen modlar sürüm değişiminde güncellenmez; yükleyici değişince bütün modlar kenara alınır.
- Mod ekleme/silme/açıp kapatma ve ayar değişiklikleri yalnızca sunucu kapalıyken yapılabilir.
- NeoForge yalnızca Minecraft 1.20.2 ve üstünde desteklenir. Quilt desteklenmez.
- CurseForge araması ve paketleri için panelin bir vulu hesabına bağlı olması gerekir (*vulu Packs* sayfası). Bazı modların yapımcıları otomatik indirmeye izin vermez; bunları panelin gösterdiği bağlantıdan senin indirmen gerekir.
- RAM kutucuğu sürecin gerçek bellek kullanımını gösterir; `-Xmx` yalnızca heap'i sınırladığından değer, heap limitinden %10-25 yüksek olabilir (normaldir).

## Katkıda bulunma

- **Hata bildirimi:** bir *issue* açın; panelin gösterdiği hata mesajını, Minecraft sürümünü, yükleyiciyi ve işletim sisteminizi ekleyin (şifre ve kişisel bilgileri çıkarın).

## Lisans

[AGPL-3.0](LICENSE). Paneli özgürce kullanabilir, değiştirebilir ve dağıtabilirsiniz; değiştirilmiş bir sürümü dağıtan ya da web üzerinden hizmet olarak sunan, kaynak kodunu da aynı lisansla açmalıdır.

"vulu" adı ve VL logosu lisansa dahil değildir: kendi sürümünüzü dağıtırken farklı bir ad ve logo kullanın.
