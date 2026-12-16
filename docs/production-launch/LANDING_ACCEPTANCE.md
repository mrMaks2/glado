# Приёмка публичной страницы

Локальный production build: **http://127.0.0.1:4183/**.
Снимки: [до desktop](evidence/landing-before/1440.png),
[до mobile](evidence/landing-before/390.png),
[после desktop](evidence/landing-after/1440.png),
[после mobile](evidence/landing-after/390.png).
В каталоге after также 1280, 768 и 360 px; первый экран — `*-first-screen.png`.
Снимки и manifest должны относиться к одному итоговому образу.

Воспроизведение из frontend:

```powershell
$env:RELEASE_PREVIEW_URL='http://127.0.0.1:4183'
$env:RELEASE_CAPTURE_DIR='C:/my_projects/Glado/glado/docs/production-launch/evidence/landing-after'
node scripts/capture_release_landing.mjs
$env:RELEASE_EVIDENCE_DIR='C:/my_projects/Glado/glado/docs/production-launch/evidence/browser'
$env:RELEASE_SMTP_JOURNEY='1'
node scripts/audit_release_browser.mjs
```

Проверяются: реальные страницы без JS (включая условия и реквизиты), canonical,
title/description/OG/FAQ/цены из одного источника, sitemap/robots, настоящий 404,
private shell noindex, CTA, клавиатура вкладок, Escape/возврат focus, mobile overflow,
отказ от необязательной аналитики, регистрация/email/login. Согласие и отказ
покрыты также frontend/backend tests. Неизвестный адрес не становится HTTP 200.

Метрики и профиль — [browser-acceptance.json](evidence/browser/browser-acceptance.json).
Три холодных запуска desktop (1440, CPU1, 20 ms, 10 Mbit/s) и mobile
(390, DPR1, CPU4, 150 ms, 1.6 Mbit/s), Chromium/CDP. INP получен web-vitals
после реальных взаимодействий; это локальные измерения, не TBT и не field p75.
Цели LCP≤2500 ms, INP≤200 ms, CLS≤0.1. При превышении показывается фактический
результат и ограничение; полевая статистика пока отсутствует.

Финальный build: frontend `92ad5e2` (полный SHA/ID в manifest).

| Профиль | LCP, три запуска ms | INP, три запуска ms | CLS |
|---|---|---|---|
| Desktop |628 /1204 /304 |64 /40 /48 |0 /0 /0 |
| Mobile4G CPU4 |1696 /1188 /1524 |64 /96 /64 |0 /0 /0 |

Все6 финальных запусков укладываются в локальные цели, ошибок hydration0.
Предыдущий build давал mobile3588 /2688 /1484 ms; результат сохранён в
[browser-before-image-priority](evidence/browser-before-image-priority/browser-acceptance.json).
Последняя правка: статический hero сначала декодируется и рисуется, затем
подключается React; timeout2 s сохраняет запуск при недоступном изображении.
Публичные ссылки работают из HTML. Это не выбор лучшего прогона того же кода:
есть отдельный коммит, новый image и повтор полного профиля. Эти локальные
Chromium/CDP замеры не заменяют реальный телефон, сеть/хост и field p75.

Сквозной путь нового клиента: регистрация201 → локальный SMTP → verify → login →
учебный WB-кабинет → отдельный worker → completed sync → непустой отчёт;
`email_verified/cabinet_connected/sync_ready` и60 учебных строк сохранены сервером.
[Факты без email/токенов](evidence/new-user-flow.json). Внешняя доставка и реальный
WB не проверены. Снимки1440/1280/768/390/360: overflow0, broken images0;
desktop/mobile/полная страница просмотрены визуально. Клавиатура/reduced-motion
проверены инженерно; формальная WCAG-сертификация не заявляется.

Ориентиры: [Google Search Essentials](https://developers.google.com/search/docs/essentials),
[Core Web Vitals](https://web.dev/articles/vitals),
[методика web-vitals](https://github.com/GoogleChrome/web-vitals).
Техническое SEO не гарантирует позиции. Реальных пользовательских испытаний и
доказательства роста конверсии нет; проведён сценарный инженерный просмотр.
