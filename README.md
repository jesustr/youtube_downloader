# YouTube Video İndirici

Windows 10 ve Windows 11 üzerinde çalışan, `yt-dlp`, FFmpeg ve Python `tkinter`
ile hazırlanmış masaüstü video indirme uygulamasıdır. Tam videoyu veya seçilen
zaman aralığını MP4 olarak indirebilir; yalnızca ses seçeneğinde MP3 üretebilir.

> Bu uygulama yalnızca indirme hakkına sahip olduğunuz, size ait olan veya içerik
> sahibinin indirilmesine izin verdiği içeriklerde kullanılmalıdır. YouTube
> koşullarına ve yürürlükteki telif kurallarına uymak kullanıcının
> sorumluluğundadır.

## Özellikler

- Video başlığı ve süresini indirmeden alma
- En iyi, 1080p, 720p ve 480p kalite seçenekleri
- Kurgu programları ve eski cihazlar için "Uyumlu" kalite (H.264, HDR olmadan, en fazla 1080p)
- En iyi ses akışını MP3'e dönüştürme
- Tam video veya doğrulanmış başlangıç/bitiş aralığı
- Hızlı (stream copy) ve hassas (H.264/AAC) kesim
- İndirme boyutu, hız, kalan süre ve FFmpeg ilerlemesi
- Arka plan thread'i sayesinde yanıt vermeye devam eden arayüz
- Etkin indirme/kesme işlemini iptal etme
- Aynı adlı çıktılara otomatik `(1)`, `(2)` numarası ekleme
- Dönen UTF-8 günlükleri (`logs/app.log`, en fazla 3 yedek)

## Gereksinimler

- Windows 10 veya Windows 11
- Python 3.11 veya üzeri
- İnternet bağlantısı
- FFmpeg
- Deno (YouTube'un JavaScript doğrulamasını çözmek için)

`tkinter`, resmi Windows Python kurulumuyla birlikte gelir. Python kurucusunda
isteğe bağlı bileşenleri kaldırdıysanız Python'ı yeniden kurup Tcl/Tk bileşenini
etkinleştirin.

## Python kurulumu

1. [python.org](https://www.python.org/downloads/windows/) üzerinden Python
   3.11 veya daha yeni sürümü indirin.
2. Kurulum penceresinde **Add Python to PATH** seçeneğini işaretleyin.
3. Komut İstemi'nde `python --version` veya `py -3 --version` çalıştırarak
   kurulumu doğrulayın.

## FFmpeg kurulumu

Uygulama önce proje içindeki `bin\ffmpeg.exe` dosyasını, sonra sistem `PATH`
değişkenini denetler.

### Kolay yöntem

1. Güvenilir bir FFmpeg Windows derlemesi indirin.
2. Arşivdeki `ffmpeg.exe` dosyasını projenin `bin` klasörüne kopyalayın:
   `youtube_downloader\bin\ffmpeg.exe`
3. Uygulamayı yeniden başlatın.

### PATH yöntemi

1. FFmpeg arşivini kalıcı bir klasöre çıkarın.
2. `ffmpeg.exe` dosyasını içeren `bin` klasörünü Windows `PATH` değişkenine
   ekleyin.
3. Yeni Komut İstemi açıp `ffmpeg -version` komutunu çalıştırın.

FFmpeg bulunmazsa uygulama kapanmaz; açıklayıcı uyarı gösterir. Video/ses
birleştirme, MP3 dönüşümü ve kesme için FFmpeg zorunludur.

## Otomatik kurulum

1. Proje klasörünü açın.
2. `install.bat` dosyasına çift tıklayın.
3. Betik Python sürümünü denetler, `.venv` sanal ortamını oluşturur, `pip` ve
   `yt-dlp` paketini kurar. Deno bulunmuyorsa Windows `winget` aracılığıyla
   kullanıcı hesabına kurar.
4. “Kurulum tamamlandı” mesajını bekleyin.

Yol içinde boşluk bulunması desteklenir. Kurulum hata verirse pencere açık kalır
ve hata metnini gösterir.

## Çalıştırma

Kurulumdan sonra `run.bat` dosyasına çift tıklayın. Bir başlangıç hatası olursa
pencere kapanmaz; ayrıntılar `logs\app.log` dosyasında bulunur.

## Manuel kurulum

Proje klasöründe Komut İstemi veya PowerShell açın:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

## Tam video indirme

1. Tek bir YouTube video bağlantısı yapıştırın.
2. **Video Bilgilerini Getir** düğmesine basın.
3. Kaliteyi seçin.
4. **Videonun tamamını indir** seçeneğini işaretleyin.
5. İsterseniz çıktı klasörünü değiştirin ve **İndir** düğmesine basın.

Video ve ses ayrı akışlardaysa yt-dlp bunları indirir ve FFmpeg ile MP4 olarak
birleştirir. YouTube'da tam olarak seçilen üst sınır bulunmuyorsa o sınırı
aşmayan en iyi uygun format seçilir.

## Zaman aralığı indirme

**Belirli zaman aralığını indir** seçeneğini işaretleyip başlangıç ve bitiş
değerlerini girin. Desteklenen örnekler:

- `90`
- `01:30`
- `00:01:30`
- `1:20:15`

Bitiş başlangıçtan büyük ve video süresinden küçük/eşit olmalıdır. Aralık videonun
%90'ından kısaysa uygulama yalnızca o bölümün baytlarını indirir (uzun videolardan
kısa kesit almak çok daha hızlıdır) ve FFmpeg ile keser. Bu yapılamazsa veya aralık
videonun neredeyse tamamıysa, video geçici klasöre tam indirilir ve sonra kesilir. Başarılı veya
iptal edilmiş işlemlerin geçici dosyaları temizlenir. Başarısız işlemde kurtarma
ve inceleme amacıyla geçici klasörün yolu hata mesajında gösterilir.

## Hızlı ve hassas kesim farkı

### Hızlı kesim

- `-c copy` kullanır ve yeniden kodlama yapmaz.
- Çok hızlıdır ve kalite kaybı oluşturmaz.
- Video başlangıcı en yakın keyframe'e bağlı olduğundan birkaç saniye sapabilir.
- Bazı kaynaklarda oynatıcı uyumluluğu hassas kesime göre daha düşük olabilir.

### Hassas kesim

- Videoyu `libx264`, `preset=veryfast`, `crf=20`; sesi AAC ile yeniden kodlar.
- Başlangıç ve bitiş noktaları çok daha doğrudur.
- Daha fazla CPU kullanır ve daha uzun sürer.
- `yuv420p` ve MP4 fast-start ayarları geniş Windows oynatıcı uyumluluğu sağlar.

MP3 aralıklarında hızlı mod sesi kopyalar; hassas mod MP3'ü yeniden kodlayarak
kesim noktasını daha doğru üretir.

## İptal

**İptal** düğmesi yt-dlp ilerleme hook'una iptal sinyali gönderir; uygulamanın
başlattığı FFmpeg birleştirme, MP3 dönüştürme veya kesme sürecini Windows'ta alt
süreçleriyle kapatır. Sonrasında arayüz yeniden kullanılabilir olur; geçici
işlem klasörü ve hedef klasördeki kısmi aktarım dosyası temizlenir.

## yt-dlp güncelleme

YouTube tarafındaki değişiklikler eski yt-dlp sürümlerini bozabilir. Arayüzdeki
**yt-dlp Güncelle** düğmesi etkin Python ortamında şu işlemi çalıştırır ve tam
çıktıyı ayrı pencerede gösterir:

```powershell
python -m pip install --upgrade yt-dlp
```

Elle güncellemek için:

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade yt-dlp
```

## Yaygın hatalar

- **“n challenge solving failed” / yalnızca görsel formatlar:** YouTube'un yeni
  JavaScript doğrulaması çözülememiştir. `install.bat` dosyasını yeniden
  çalıştırın veya `winget install DenoLand.Deno` komutuyla Deno'yu kurup
  uygulamayı yeniden başlatın. Uygulama Deno ile yt-dlp'nin önerdiği
  `ejs:github` çözücüsünü etkinleştirir.
- **HTTP 403 Forbidden:** YouTube'un varsayılan `android_vr` istemcisi medya
  adreslerini reddedebilir. Uygulama herkese açık videolarda önce gömülü
  (`web_embedded`) istemciyi çerezsiz kullanır; 403 üreten `android_vr` ve
  `web_creator` istemcileri dışlanır.
- **“Sign in to confirm you're not a bot” / bot doğrulaması:** Uygulama herkese
  açık videolarda önce çerez kullanmadan çalışır. Böylece aynı `cookies.txt`
  dosyası her videoda tüketilmez. Çerez yalnızca gerçekten oturum gerektiğinde
  yedek olarak kullanılır. Gizli mod gerekmez; gerekirse normal Chrome
  penceresinden Get cookies.txt LOCALLY ile yeni bir dosya seçin.
- **FFmpeg bulunamadı:** `bin\ffmpeg.exe` ekleyin veya FFmpeg `bin` klasörünü
  PATH'e ekleyip uygulamayı yeniden başlatın.
- **Video bulunamadı / özel video:** Bağlantıyı ve erişim izninizi denetleyin.
  Uygulama hesap çerezlerini veya özel video erişimini otomatik kullanmaz.
- **Yaş/bölge kısıtlaması:** İçerik oturum veya farklı bölge gerektiriyorsa
  uygulama bu kısıtlamayı aşmaz.
- **Format bulunamadı:** Başka bir kalite seçin ve yt-dlp'yi güncelleyin.
- **İnternet bağlantısı yok:** Bağlantıyı, güvenlik duvarını ve DNS'i denetleyin.
- **Yazma izni yok:** Belgeler veya kullanıcı profilinizdeki başka bir klasörü
  seçin; korumalı sistem klasörlerini kullanmayın.
- **Disk alanı yetersiz:** Birleştirme ve kesme sırasında kaynak ile çıktı aynı
  anda bulunabileceğinden çıktı boyutunun birkaç katı boş alan bırakın.
- **Hatalı zaman:** Yalnızca rakam ve `:` kullanın; virgül ve negatif değer
  desteklenmez.
- **Genel indirme hatası:** `logs\app.log` dosyasını inceleyin. Başarısız
  işlemde gösterilen `temp\islem_*` klasörü tanı koymaya yardımcı olabilir.

## Testler

Zaman dönüştürme ve Windows dosya adı temizleme testlerini çalıştırmak için:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Testler `90`, `01:30`, `00:01:30`, `1:20:15` değerlerini ve çeşitli hatalı
girdileri kapsar.

## Proje yapısı

```text
youtube_downloader/
├── app.py
├── downloader.py
├── ffmpeg_tools.py
├── utils.py
├── requirements.txt
├── install.bat
├── run.bat
├── README.md
├── bin/
├── downloads/
├── temp/
├── logs/
└── tests/
    └── test_utils.py
```
