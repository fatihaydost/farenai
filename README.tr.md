<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
  <img alt="FarenAI" src="docs/brand/logo-light.svg" height="64" />
</picture>

**Her web sayfasını izleyin. Yalnız değiştiğinde haber alın.**

[![CI](https://github.com/fatihaydost/farenai/actions/workflows/ci.yml/badge.svg)](https://github.com/fatihaydost/farenai/actions/workflows/ci.yml)
[![Lisans: MIT](https://img.shields.io/badge/lisans-MIT-1D4B43.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-1D4B43.svg)
![Yerelde çalışır](https://img.shields.io/badge/yerelde-%C3%A7al%C4%B1%C5%9F%C4%B1r-1D4B43.svg)

[English](README.md) · **Türkçe** · [Web sitesi](https://fatihaydost.github.io/farenai/tr/)

</div>

FarenAI web sayfalarını canlı tablolara çevirir ve sayfada gerçekten bir şey değiştiğinde size haber verir. Bir adres verip neyi izleyeceğini söylersiniz. Bir yapay zekâ ajanı sayfayı bir kez inceler ve onun için küçük bir çıkarıcı (extractor) yazar. Bundan sonraki kontroller sizin bilgisayarınızda, ağ erişimi olmayan bir Docker sandbox'ında, yapay zekâ modeli çağrılmadan çalışır ve maliyeti $0'dır. Bir kayıt eklendiğinde, değiştiğinde ya da kaldırıldığında neyin değiştiğini bağlantılarıyla anlatan kısa bir özet gelir. Site tasarımını değiştirip çıkarıcı bozulursa FarenAI bunu fark eder, çıkarıcıyı kendisi onarır ve farkı size gösterir.

<p align="center">
  <img src="docs/media/farenai-demo-tr.gif" alt="26 saniyede FarenAI: sayfa ekleyin, ajan okusun, bir kez onaylayın, değişince özet alın, tasarım değişince kendini onarsın" width="800" />
</p>

## Nasıl çalışır

1. **Sayfayı ekleyin.** Adresi yapıştırıp neyi takip edeceğinizi yazın ya da bir örnekle başlayın (burslar, fiyat ve stok, ürün katalogları, resmî duyurular).
2. **Ajan sayfayı okur.** Explorer ajanı sayfaya bakar, bir Python çıkarıcı yazar, onu ağsız bir sandbox'ta dener ve size örnek kayıtları gösterir.
3. **Bir kez onaylarsınız.** Onay, alanları ve kayıt kimliğini kilitler. Ardından iki bağımsız kontrol çıkarıcıyı canlı sayfayla karşılaştırır. Bundan sonra olağan kontroller hiç yapay zekâ çağrısı yapmaz.
4. **Değişiklikler özete dönüşür.** Kayıtlar değişince Analist ajanı bağlantılı kısa bir özet yazar. Değişmeyen kontroller sessiz kalır. İlgili sayfaları bir **grupta** toplarsanız hepsi için tek özet alırsınız.
5. **Bozulma kendiliğinden onarılır.** Sayfanın düzeni değişirse Health Canary gerçek bir tasarım değişikliğini boş ya da gerçekten kısalmış bir sayfadan ayırır. Model yeni sayfayı bir kez okuyup kayıtları listeler, çıkarma kurallarını bu listeden bir algoritma türetir. Kural çıkmazsa model kod yazar. İkisi de ancak modelin okuduğu kayıtların aynısını verirse canlıya geçer; vermezse karar size kalır. PDF, JSON ve çok sayfalı kaynaklarda onarım, sayfada hâlâ görünen bilinen kayıtlarla denetlenir. Onarım doğrulanana kadar son sağlıklı kayıtlar görünür kalır.

## Özellikler

- **Statik sayfalar, JavaScript uygulamaları ve PDF'ler.** FarenAI sayfayı okumanın en hafif yolunu seçer: düz HTTP, sandbox'taki PDF ayrıştırıcı ya da JavaScript ile çizilen sayfalar için yalıtılmış bir başsız tarayıcı.
- **Olağan durumda $0.** Olağan kontroller deterministik bir çıkarıcı çalıştırır. Yapay zekâ yalnız sayfayı öğrenmek, gerçek değişiklikleri özetlemek ve bozulmayı onarmak için kullanılır. Siz açmadıkça yalnız ücretsiz OpenRouter modellerine izin verilir.
- **Ayarlanabilir özetler.** Öğeleri ilgili ya da ilgisiz diye işaretleyin, sonra bu geri bildirimi susturma ve öne çıkarma kurallarına çevirin. Kurallar değişiklikleri yapay zekâ çağrısından önce süzer.
- **Agent X-Ray.** Her çalıştırmayı, token kullanımını, çıkarıcının tüm sürümlerini ve bir onarımın satır satır farkını görün, tek tıkla eski sürüme dönün.
- **Bildirimler.** Uygulama içinde web uyarıları, isterseniz geri bildirim düğmeli Telegram mesajları.
- **Onaylı araçlar.** MCP sunucuları bağlayabilirsiniz. Araçlar kapalı başlar ve Analist'in önerdiği her eylem siz onaylayana kadar kuyrukta bekler.
- **Türkçe ve İngilizce.** Arayüz, özetler ve ajanların notları Ayarlar'da seçtiğiniz dili izler.
- **Yerel ve gizli.** API yalnız sizin bilgisayarınızda dinler, sırlar şifreli saklanır ve özel ya da iç ağ adreslerine giden istekler engellenir.

## Ekran görüntüleri

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/tr/01-today.png" alt="Bugün sayfası: bir grupta üç yenilik, bütün kaynaklar sağlıklı" /></td>
    <td width="50%"><img src="docs/screenshots/tr/05-source.png" alt="İzlenen bir kaynak: solda kayıtlar, sağda bir yeni ve iki değişen kaydı işaretleyen radar" /></td>
  </tr>
  <tr>
    <td><sub><b>Bugün.</b> Gece yarısından beri değişenler, gruplara göre.</sub></td>
    <td><sub><b>Kaynak.</b> Solda kayıtlar durur, radar yeni ve değişen kayıtları işaretler.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/tr/06-group.png" alt="Kaynakları için tek yapay zekâ özeti ve haritası olan grup sayfası" /></td>
    <td><img src="docs/screenshots/tr/04-schema.png" alt="Onay ekranı izlenecek alanları ve kontrol sıklığını gösterir" /></td>
  </tr>
  <tr>
    <td><sub><b>Grup.</b> İlgili kaynaklar ve değişenler için tek özet.</sub></td>
    <td><sub><b>Onay.</b> İzlenecek alanlar ve kontrol sıklığı. Bir alanın değişikliklerini izlemek istemiyorsanız etiketine tıklayın.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/tr/08-self-healed.png" alt="Site yenilenince çıkarıcısı onarılan bir kaynağın X-Ray geçmişi" /></td>
    <td><img src="docs/screenshots/tr/09-xray-diff.png" alt="X-Ray çıkarıcı sürümlerini ve otomatik onarımın farkını gösterir" /></td>
  </tr>
  <tr>
    <td><sub><b>Kendini onarma.</b> Site yenilendi, çıkarıcı kendini onardı ve yeniden doğrulanıyor.</sub></td>
    <td><sub><b>X-Ray.</b> Çıkarıcı sürümleri, onarım farkı ve tek tıkla geri alma.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/tr/07-alerts.png" alt="Değişen kayıtlara bağlantı veren açık bir uyarı" /></td>
    <td><img src="docs/screenshots/tr/11-settings.png" alt="Ayarlar: yapay zekâ sağlayıcıları ve hangi işi hangi modelin yaptığı" /></td>
  </tr>
  <tr>
    <td><sub><b>Uyarılar.</b> Bütün özetler tek yerde, değişen kayıtların bağlantılarıyla.</sub></td>
    <td><sub><b>Ayarlar.</b> Yapay zekâ sağlayıcıları ve hangi işi hangi modelin yaptığı.</sub></td>
  </tr>
</table>

<details>
<summary>Daha fazlası: açık tema ve telefon</summary>
<br />
<img src="docs/screenshots/tr/05-source-light.png" alt="Açık temada kaynak sayfası" width="100%" />
<p align="center"><img src="docs/screenshots/tr/10-mobile.png" alt="Telefonda kaynak sayfası" width="320" /></p>
</details>

## Kurulum

### Gerekenler

- Python 3.12 ya da üstü ve [uv](https://docs.astral.sh/uv/)
- Node.js 20 ya da üstü ve npm
- Çalışan bir Docker (çıkarıcılar ve PDF ayrıştırma konteynerde çalışır)
- Yapay zekâ ajanları için bir [OpenRouter](https://openrouter.ai/) API anahtarı. Varsayılan olarak ücretsiz modeller kullanılır.

### 1. Kurun

```bash
git clone https://github.com/fatihaydost/farenai.git
cd farenai
uv sync
uv run faren sandbox build      # ağsız çıkarıcı sandbox'ı
uv run faren browser build      # isteğe bağlı: yalnız JavaScript ile çizilen sayfalar için (~1 GB)
```

### 2. API anahtarını ekleyin

```bash
mkdir -p ~/.config/faren
echo "OPENROUTER_API_KEY=sk-or-v1-..." > ~/.config/faren/.env
chmod 600 ~/.config/faren/.env
```

`OPENROUTER_API_KEY` değişkenini kabukta da tanımlayabilir ya da `FAREN_SECRETS_PATH` ile başka bir dosya gösterebilirsiniz.

### 3. Çalıştırın

Sunucuyu bir terminalde, web uygulamasını başka bir terminalde başlatın:

```bash
uv run faren                 # API: http://127.0.0.1:8000, zamanlayıcı dahil
```

```bash
cd frontend
npm install
npm run dev                  # web uygulaması: http://127.0.0.1:5173
```

http://127.0.0.1:5173 adresini açıp **Kaynak ekle**'ye tıklayın.

> [!TIP]
> Gerçek sitelere dokunmadan denemek mi istiyorsunuz? `uv run faren demo` API'yi küçük bir yerel test sitesiyle (http://127.0.0.1:8765/announcements) birlikte başlatır. Bu sitenin düzenini istediğiniz an değiştirebilirsiniz. Bir dakika içinde gerçek bir değişikliği ve kendini onarmayı izlemek için kullanın. Demo, test sitesini sürümler arasında değiştiren komutları ekrana yazar.

## Kullanım

**Kaynak ekleyin.** **Kaynak ekle**'ye tıklayın, bir ad ve sayfa adresi girin. İsterseniz neyin takip edileceğini de yazın, örneğin "son başvuru tarihi ve tutarıyla yeni burs ilanları". Sık görülen durumlarda açıklamayı hazır bir örnek doldurur. Sayfa tarayıcı gerektirmiyorsa okuma yöntemini otomatikte bırakın.

**Önizlemeyi onaylayın.** Birkaç saniye sonra FarenAI bulduğu kayıtları ve kilitleyeceği alanları gösterir. Sıra, puan, oy ya da görüntülenme sayısı gibi neredeyse her ziyarette değişen alanlar uyarı üretmemeli: onaylamadan önce bu alanların **Değişiklik izlenir** etiketine tıklayıp takibi kapatın. Önizleme yanlışsa **Geri bildirimle yeniden dene** ile neyin düzeltileceğini yazın. Sayfanın ne sıklıkla kontrol edileceğini seçip onaylayın; varsayılan saatte birdir. İlk kontrol hemen başlar.

**Doğrulamaya bırakın.** Kaynak *Doğrulama 0/2* ile başlar. Her kontrol, çıkarıcıyı sayfanın bağımsız bir okumasıyla karşılaştırır. İki farklı kayıt kümesi tuttuğunda kaynak **Otomatik ($0)** moda geçer. Aralığı kaynağın **Kontrol** sekmesinden değiştirebilir, **Otomatik kontrol**'ü kapatabilir ya da istediğiniz an **Şimdi kontrol et**'e basabilirsiniz. Sayfa bir anda boş gelirse kayıtlarınız silinmez: FarenAI buna ancak en az bir saate yayılan üç boş kontrolden sonra inanır. İlgilenmenizi gerektiren kaynak uyarı gönderir ve en çok saatte bir yeniden denenir.

**Özetleri okuyun.** Kayıtlar değişince kaynak sayfasında ve **Uyarılar**'da bir değişiklik özeti çıkar. Öğeleri 👍 ya da 👎 ile değerlendirin. Birkaç kaynağı tek özet ve tek zamanlama altında toplamak için bir grup oluşturun.

**Gürültüyü ayarlayın.** **Ayarlar → Bildirimler**'de susturma kuralları (örneğin "Sponsorlu") ve öne çıkarma kuralları ekleyin ya da değerlendirmelerinizi kurala çevirmek için **Geri bildirimden kural çıkar**'a tıklayın. Susturma kuralları eşleşen değişiklikleri yapay zekâ çağrısından önce eler.

**Site değiştiğinde.** Bir şey yapmanız gerekmez. Kaynak önce *Onarılıyor*, sonra *Doğrulama* durumunu gösterir ve onarılan çıkarıcı doğrulanınca Otomatik moda döner. Çıkarıcıda neyin değiştiğini görmek, bir düzenlemeyi sandbox'ta denemek ya da eski bir sürüme dönmek için kaynakta **X-Ray**'i açın.

**Kaynağı kaldırın.** Kaynak sayfasının en altındaki **Kaynağı sil**, onaydan sonra kaynağı kayıtları, geçmişi ve sürümleriyle birlikte siler.

**Telegram (isteğe bağlı).** `~/.config/faren/.env` dosyasına `TELEGRAM_BOT_TOKEN` ve `TELEGRAM_CHAT_ID` ekleyip sunucuyu yeniden başlatın. Sonra **Ayarlar → Bildirimler**'de bildirimleri açıp bir test mesajı gönderin.

## Yapılandırma

FarenAI ayarları ortam değişkenlerinden ya da `~/.config/faren/.env` dosyasından okur.

| Değişken | Ne işe yarar | Varsayılan |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | Yapay zekâ ajanlarının anahtarı | tanımsız: yapay zekâ özellikleri kapalı |
| `FAREN_SECRETS_PATH` | Başka bir sır dosyası | `~/.config/faren/.env` |
| `FAREN_DB_PATH` | SQLite veritabanının yeri | `~/.local/share/faren/faren.db` |
| `FAREN_ALLOW_PAID_MODELS` | Ücretli modellere izin için `1` | yalnız ücretsiz modeller |
| `FAREN_GLOBAL_DAILY_TOKEN_BUDGET` | Tüm ajanlar için günlük token sınırı | `1000000` |
| `FAREN_MASTER_KEY_PATH` | Saklanan sırları şifreleyen anahtar | `~/.config/faren/master.key` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram bildirimleri | tanımsız |

Modeller, yedek sırası ve token kullanımı **Ayarlar → Modeller**'den yönetilir. Korumalı sayfalar için oturum başlıkları ya da çerezler **Ayarlar → Gizli Anahtarlar**'a girilir. Bunlar şifreli saklanır ve yalnız izin verdiğiniz alan adlarına gönderilir.

> [!NOTE]
> `--db-path` ya da `FAREN_DB_PATH` kullanıyorsanız imajları o veri dizini için de oluşturun: `uv run faren --db-path <yol> sandbox build` (ve `browser build`). Her veri dizini kendi sabitlenmiş imaj kimliklerini tutar.

## Güvenlik

- Üretilen çıkarıcılar ve PDF ayrıştırıcılar, ağı ve yetkisi olmayan, salt okunur bir konteynerde root olmayan bir kullanıcıyla çalışır. Bellek, işlemci ve süreç sayısı sınırlıdır.
- JavaScript sayfaları ayrı bir tarayıcı konteynerinde çizilir. Konteynerin dışarıya tek çıkışı, yalnız herkese açık adreslerde 80 ve 443 portlarına izin veren, ana makinedeki bir vekil sunucudur.
- Her giden istek önce DNS'i çözer. Özel, loopback, link-local ve bulut metadata adreslerini reddeder.
- API yalnız `127.0.0.1` üzerinde dinler ve `Host` ile `Origin` başlıklarını denetler.
- Sayfa metni modellere güvenilmeyen veri olarak verilir, özetlerdeki bağlantılar yalnız çıkarılan kayıtlardan gelir ve sırlar günlüklerden, anlık görüntülerden ve istemlerden temizlenir.
- Analist kendi başına araç çalıştıramaz. MCP araçları kapalı başlar ve önerilen her eylem sizin onayınızı bekler.

## Geliştirme

```bash
uv run ruff check backend && uv run mypy backend
uv run pytest -m "not docker and not llm_live"     # hızlı test takımı
uv run pytest -m docker                            # gerçek Docker sandbox ve tarayıcı testleri
cd frontend && npm run typecheck && npm test && npm run build
```

Arka uç SQLite kullanan bir FastAPI uygulamasıdır (`backend/faren`), web uygulaması Vite ile derlenen React ve TypeScript'tir (`frontend`). FarenAI [MIT lisansı](LICENSE) ile yayımlanır.
