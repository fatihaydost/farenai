import { getActiveLocale, tx, type Locale } from "../i18n";

type Rule = readonly [pattern: RegExp, tr: string, en: string];

// First match wins, so specific causes come before general ones.
const RULES: readonly Rule[] = [
  [
    /name or service not known|nodename nor servname|temporary failure in name resolution|no address associated|getaddrinfo|dns/i,
    "Bu adreste bir site bulunamadı. Adresin yazımını ve internet bağlantınızı kontrol edin.",
    "No site was found at this address. Check the spelling and your internet connection.",
  ],
  [
    /\(HTTP (?:404|410)\)|HTTP status (?:404|410)/i,
    "Sayfa bulunamadı (404). Adres değişmiş ya da sayfa kaldırılmış olabilir.",
    "The page was not found (404). It may have moved or been removed.",
  ],
  [
    /\(HTTP 401\)|HTTP status 401/i,
    "Site giriş istiyor (401). Ayarlardan bir site girişi kaydedip kaynağı onunla inceleyin.",
    "The site asks for a sign-in (401). Save a site sign-in in Settings and inspect the source with it.",
  ],
  [
    /\(HTTP (?:403|429)\)|HTTP status (?:403|429)/i,
    "Site bu isteği geri çevirdi. Giriş isteyen ya da otomatik ziyareti engelleyen bir sayfa olabilir; bir süre sonra yeniden deneyin.",
    "The site refused the request. The page may need a sign-in or block automated visits; try again later.",
  ],
  [
    /\(HTTP 5\d\d\)|HTTP status 5\d\d/i,
    "Site şu anda hata veriyor. Bir süre sonra yeniden deneyin.",
    "The site is returning an error right now. Try again later.",
  ],
  [
    /ssrf_blocked|blocked by SSRF policy/i,
    "Bu adres yerel ağa, bu bilgisayara ya da özel bir IP aralığına işaret ediyor. FarenAI güvenlik nedeniyle bu adresleri izlemez; herkese açık bir web sayfası girin.",
    "This address points to a local network, this computer or a private IP range. For safety FarenAI does not monitor such addresses; enter a public web page.",
  ],
  [
    /^too_many_redirects/i,
    "Site sürekli başka bir adrese yönlendiriyor. Sayfayı tarayıcınızda açıp son adresi kopyalayın.",
    "The site keeps redirecting. Open the page in your browser and copy the final address.",
  ],
  [
    /^response_too_large/i,
    "Sayfa okunamayacak kadar büyük. Daha dar bir liste sayfası seçin.",
    "The page is too large to read. Pick a narrower list page.",
  ],
  [
    /^secret_binding_error|is not authorized for host|^Referenced secret/i,
    "Seçilen site girişi bu adreste kullanılamıyor. Ayarlardaki izinli alan adlarını kontrol edin.",
    "The chosen sign-in cannot be used on this address. Check its allowed domains in Settings.",
  ],
  [
    /^timeout\b/i,
    "Site zamanında yanıt vermedi. Bir süre sonra yeniden deneyin.",
    "The site did not answer in time. Try again later.",
  ],
  [
    /^network_error/i,
    "Siteye bağlanılamadı. Adresi ve internet bağlantınızı kontrol edin.",
    "Could not connect to the site. Check the address and your internet connection.",
  ],
  [
    /LLM chain exhausted[\s\S]*(?:timed out|deadline|rate limit|429|quota)/i,
    "Yapay zekâ modeli zamanında yanıt vermedi. Ücretsiz modeller yoğun saatlerde yavaşlar; birkaç dakika sonra yeniden deneyin.",
    "The AI model did not answer in time. Free models slow down at busy hours; try again in a few minutes.",
  ],
  [
    /LLM (?:chain exhausted|router error)/i,
    "Yapay zekâ modeli kullanılabilir bir yanıt veremedi. Yeniden deneyin ya da Ayarlar'dan başka bir model seçin.",
    "The AI model could not give a usable answer. Try again or pick another model in Settings.",
  ],
  [
    /No LLM provider is configured/i,
    "Henüz bir yapay zekâ modeli bağlı değil. Ayarlar'daki Yapay zekâ bölümünden bir anahtar ekleyin.",
    "No AI model is connected yet. Add a key in the AI section of Settings.",
  ],
  [
    /Another exploration session is already running/i,
    "Şu anda başka bir sayfa inceleniyor. O bitince yeniden deneyin.",
    "Another page is being inspected right now. Try again when it finishes.",
  ],
  [
    /^Explorer session reached maximum turn limit/i,
    "Sayfadaki liste izin verilen deneme sayısında çözülemedi. Aşağıya hangi listeyi istediğinizi yazıp yeniden deneyin.",
    "The list on this page could not be worked out within the allowed attempts. Describe the list you want below and try again.",
  ],
  [
    /^Explorer gave up:[\s\S]*(?:javascript|client-side|page shell)/i,
    "Sayfanın içeriği JavaScript ile sonradan yükleniyor. Tarayıcıyla okumayı deneyin.",
    "The page loads its content later with JavaScript. Try reading it with the browser.",
  ],
];

/** Plain-language cause and next step for a known technical failure, or `null`. */
export function explainFailure(
  message: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string | null {
  if (message === null || message === undefined) {
    return null;
  }
  const text = message.trim();
  const rule = RULES.find(([pattern]) => pattern.test(text));
  return rule === undefined ? null : tx(rule[1], rule[2], locale);
}
