# SEO, индексация и AI-поиск

Эта памятка описывает технический SEO-контур проекта «Церковная генеалогия» и обязательные действия после production-деплоя.

## Что уже делает приложение

- единый HTTPS canonical origin через `PUBLIC_BASE_URL`;
- 301 с альтернативного host/scheme на canonical origin;
- canonical URL без tracking query-параметров;
- canonical redirects старых/неверных category URL статей;
- `robots.txt` и `sitemap.xml`;
- `noindex` для внутреннего Search 2.0, ошибок, admin/auth;
- sitemap только для публичных индексируемых страниц;
- sitemap для статей, разделов и канонических Person/Church/Place;
- Open Graph/Twitter metadata;
- Schema.org WebSite, Article, Person/PlaceOfWorship/Place, BreadcrumbList, ItemList;
- большие image/text/video previews для индексируемых страниц;
- Google Search Console и Яндекс Вебмастер verification meta;
- Яндекс Метрика;
- опциональный IndexNow для новых/изменённых/удалённых статей.

## Google Search и generative AI

Google Search Central указывает, что для AI Overviews/AI Mode нет отдельного технического протокола: страница должна быть доступна Googlebot, индексируема и допущена к обычному поисковому сниппету.

Для проекта это означает:

1. не блокировать публичные статьи и сущности в `robots.txt`;
2. не ставить им `noindex`/`nosnippet`;
3. поддерживать внутренние ссылки и sitemap;
4. держать важные исторические данные в текстовом HTML, а не только в JS;
5. использовать структурированные данные, совпадающие с видимым содержимым;
6. использовать качественные изображения там, где они действительно относятся к материалу.

`llms.txt` специально не требуется: Google Search официально указывает, что файл не нужен для видимости или ранжирования в Search и generative AI features.

`Google-Extended` не является способом включения Google Search AI. Он относится к использованию контента некоторыми другими системами Google. Проект его сейчас не блокирует.

Google Indexing API не следует применять к обычным историческим статьям: этот API предназначен для поддерживаемых Google специальных типов контента, а не для общей индексации сайта.

Официальные документы:

- https://developers.google.com/search/docs/appearance/ai-features
- https://developers.google.com/search/docs/fundamentals/ai-optimization-guide
- https://developers.google.com/search/docs/appearance/favicon-in-search
- https://developers.google.com/search/docs/crawling-indexing/robots-meta-tag

## Яндекс Поиск и Алиса AI

Алиса AI использует страницы, уже проиндексированные Яндексом. Для включения сайта отдельная AI-разметка не требуется.

Не добавляйте запрет для `YandexAdditional` или `YandexAdditionalBot`, если содержимое должно участвовать в ответах Алисы AI.

Проект использует Яндекс Метрику. Яндекс также рекомендует совмещать sitemap, Метрику и IndexNow как способы сообщать поиску об изменениях.

Официальные документы:

- https://yandex.ru/support/webmaster/ru/alice
- https://yandex.ru/support/webmaster/ru/indexing-options/index-now
- https://yandex.ru/support/webmaster/ru/indexnow/reference
- https://yandex.ru/support/webmaster/ru/indexnow/key

## Search Console: что сделать после деплоя

1. Добавить/проверить canonical property для production-домена.
2. Проверить ownership. При необходимости задать `GOOGLE_SITE_VERIFICATION`.
3. Отправить `/sitemap.xml`.
4. URL Inspection:
   - главная;
   - одна свежая статья;
   - одна карточка персоны;
   - одна карточка храма/места;
   - одна страница раздела.
5. Убедиться, что Google видит canonical без `www` и HTTPS.
6. Проверять Pages/Indexing и ошибки structured data.
7. После накопления данных проверять Performance и Generative AI performance reports.

Meta verification — это только подтверждение владения. Она не повышает позиции сама по себе.

## Яндекс Вебмастер: что сделать после деплоя

1. Добавить production origin ровно в canonical-виде.
2. Проверить права. При необходимости задать `YANDEX_SITE_VERIFICATION`.
3. Добавить `/sitemap.xml`.
4. Проверить:
   - Индексирование → Страницы в поиске;
   - Диагностика;
   - Статистика обхода;
   - качество sitemap/robots;
   - корректность зеркала/canonical host.
5. Для критически важных страниц можно использовать штатную переиндексацию Вебмастера.
6. Для автоматических редакционных изменений включить IndexNow.

## Включение IndexNow

По умолчанию IndexNow выключен.

Сгенерируйте отдельный production-ключ длиной 8–128 символов из `A-Z a-z 0-9 -` и добавьте:

```env
INDEXNOW_KEY=YOUR_RANDOM_INDEXNOW_KEY
INDEXNOW_ENDPOINT=https://yandex.com/indexnow
INDEXNOW_TIMEOUT_SECONDS=2.0
```

После рестарта приложение автоматически отдаёт:

```text
https://<canonical-host>/<INDEXNOW_KEY>.txt
```

и отправляет best-effort уведомление после:

- публикации новой статьи;
- изменения опубликованной статьи;
- изменения slug/category опубликованной статьи — старый и новый URL;
- снятия статьи с публикации;
- soft-delete опубликованной статьи.

Сбой IndexNow не должен отменять сохранение статьи: это indexing hint, а не часть транзакции публикации.

IndexNow не гарантирует включение страницы в индекс.

## Что НЕ нужно добавлять

Не добавлять без отдельной продуктовой причины:

- `llms.txt` «ради Google»;
- фиктивные FAQ ради rich results;
- массовые страницы под варианты AI-запросов;
- скрытый текст/keyword stuffing;
- Google Indexing API для обычных статей;
- Schema.org данные, которых посетитель не видит на странице;
- canonical всех страниц пагинации на первую страницу.

## Проверка после каждого production-релиза

```text
GET /
GET /robots.txt
GET /sitemap.xml
GET /category/<slug>
GET /<category>/<article>
GET /people/<slug> или /churches/<slug>
GET /search
GET <ADMIN_ROUTE_PREFIX>/login
```

Проверить:

- публичные indexable страницы: HTTP 200, один canonical, один robots meta, ожидаемый title;
- Search 2.0: `noindex, follow`;
- 404: реальный HTTP 404 + `noindex`;
- admin/auth: `X-Robots-Tag: noindex, nofollow, noarchive`;
- `www`/HTTP: 301 на canonical HTTPS origin;
- sitemap содержит только опубликованные canonical URL;
- preview image реально доступно по URL из Open Graph/Schema.org;
- IndexNow key URL отвечает plain text, если механизм включён.

## Контентные требования для исторического проекта

Техническая индексация сама по себе недостаточна. Для поисковых и AI-систем особенно полезны уже принятые проектом правила:

- конкретные имена, варианты имён и исторические названия;
- датированные события;
- явные связи человека, храма и места;
- первоисточник возле факта;
- цитата/страница/архивный шифр там, где они известны;
- отсутствие автоматического выдумывания недостающих фактов;
- отдельная каноническая карточка одной исторической сущности вместо дублей.

Эти данные должны прежде всего помогать человеку; отдельного «текста для нейросети» создавать не нужно.
