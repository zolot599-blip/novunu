# World News Digest Bot 🌍

Автоматичний бот, який щоранку збирає головні новини з **усіх регіонів світу** (Україна та Східна Європа, Європа, Північна Америка, Латинська Америка, Азія, Близький Схід, Африка, Океанія, світова економіка й наука), стискає їх та перекладає українською за допомогою **Gemini API**, і надсилає у вигляді короткого дайджесту на **Gmail** та/або в **Telegram**.

Бот працює **безкоштовно** в хмарі через **GitHub Actions** — ваш комп'ютер може бути вимкнений.

---

## Що всередині

- `config/sources.yaml` — список RSS-джерел, збалансованих по 9 регіонах світу (можна легко додавати окремі країни).
- `src/` — модулі збору RSS, дедуплікації, ШІ-редагування через `google-genai`, форматування HTML-листа й Telegram-повідомлень та відправки.
- `.github/workflows/daily-digest.yml` — розклад щоденного запуску о 06:00 UTC (08:00 за Києвом взимку / 09:00 влітку).

---

## Покрокове налаштування (15–20 хвилин)

### Крок 1. Отримайте безкоштовний `GEMINI_API_KEY`
1. Перейдіть у [Google AI Studio](https://aistudio.google.com/apikey) або Google Cloud Vertex AI Express Mode та увійдіть у свій Google-акаунт.
2. Натисніть **Create API key** і скопіюйте ключ (працюють як ключі AI Studio формату `AIza...`, так і ключі Vertex AI Express Mode формату `AQ....`).
3. Поки до проєкту не прив'язана банківська картка (Billing), API працює на безкоштовному тарифі.

### Крок 2. Налаштуйте пароль додатку Gmail (для листів на пошту)
Звичайний пароль від Gmail для ботів не підходить — потрібен **Пароль додатка (App Password)**:
1. Переконайтеся, що у вашому Google-акаунті увімкнена двохетапна перевірка (2-Step Verification).
2. Відкрийте сторінку [App Passwords](https://myaccount.google.com/apppasswords) (або *Google Account → Security → 2-Step Verification → App passwords*).
3. Введіть назву, наприклад `World News Bot`, і натисніть **Create**.
4. Збережіть 16-символьний пароль (без пробілів) — це буде ваш `SMTP_PASSWORD`.

### Крок 3. (Опціонально) Налаштуйте Telegram-бота
Якщо хочете отримувати дайджест у Telegram (разом із поштою або замість неї):
1. Напишіть [@BotFather](https://t.me/BotFather) у Telegram команду `/newbot`, задайте ім'я й скопіюйте **токен** (`TELEGRAM_BOT_TOKEN`).
2. Надішліть створеному боту будь-яке повідомлення (наприклад, `/start`).
3. Дізнайтеся свій `TELEGRAM_CHAT_ID` через бота [@userinfobot](https://t.me/userinfobot) або відкривши у браузері `https://api.telegram.org/bot<ВАШ_ТОКЕН>/getUpdates`.

### Крок 4. Завантажте проєкт у приватний репозиторій GitHub
1. Створіть новий **Private** репозиторій на [GitHub](https://github.com/new), наприклад `world-news-digest-bot` (без ініціалізації README).
2. Відкрийте папку проєкту в терміналі (PowerShell) та виконайте:
   ```powershell
   git init
   git add .
   git commit -m "Initial world news digest bot"
   git branch -M main
   git remote add origin https://github.com/<ВАШ_ЛОГІН>/world-news-digest-bot.git
   git push -u origin main
   ```

### Крок 5. Додайте секрети в GitHub
У вашому репозиторії на GitHub перейдіть у:
**Settings → Secrets and variables → Actions → New repository secret**

Додайте такі секрети:

| Назва секрету | Обов'язково | Значення |
|---|---|---|
| `GEMINI_API_KEY` | Так | Ваш ключ із Google AI Studio |
| `SMTP_USER` | Для пошти | Ваша адреса Gmail (наприклад, `name@gmail.com`) |
| `SMTP_PASSWORD` | Для пошти | 16-символьний App Password Gmail |
| `EMAIL_TO` | Ні | Адреса отримувача (якщо відрізняється від `SMTP_USER`; можна кілька через кому) |
| `SMTP_HOST` | Ні | За замовчуванням `smtp.gmail.com` |
| `SMTP_PORT` | Ні | За замовчуванням `465` |
| `TELEGRAM_BOT_TOKEN` | Для Telegram | Токен від `@BotFather` |
| `TELEGRAM_CHAT_ID` | Для Telegram | Ваш числовий ID чату або каналу |
| `GEMINI_MODEL` | Ні | Наприклад `gemini-3.8-flash` (інакше авто-вибір із fallback) |

> Мінімум один канал доставки (`SMTP_USER`+`SMTP_PASSWORD` або `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID`) має бути налаштований для бойового запуску.

### Крок 6. Перший тестовий запуск вручну
1. Відкрийте вкладку **Actions** у репозиторії GitHub.
2. Оберіть **Daily World News Digest** зліва.
3. Натисніть **Run workflow**:
   - Спочатку поставте галочку **dry_run = true** і запустіть. Через ~30 секунд у результатах запуску з'явиться архів `world-news-digest-preview` з файлом `digest.html`, який можна відкрити в браузері.
   - Потім запустіть ще раз із **dry_run = false** і перевірте вашу пошту (та/або Telegram).

Далі бот працюватиме **автоматично щодня**.

---

## Як змінити розклад або додати нові країни

### Змінити час відправки
Відкрийте `.github/workflows/daily-digest.yml` і змініть рядок `cron`:
```yaml
schedule:
  - cron: '0 6 * * *' # хвилини години(UTC) * * *
```
Зараз налаштовано `'0 6 * * *'` — 06:00 UTC (08:00 взимку / 09:00 влітку за Києвом). Наприклад, `'0 5 * * *'` — 05:00 UTC (07:00 взимку / 08:00 влітку за Києвом).

### Додати окрему країну чи видання
Відкрийте `config/sources.yaml` і додайте джерело в потрібний регіон. Найпростіше для будь-якої країни світу — через **Google News RSS**:
```yaml
- name: "Google News Japan"
  url: "https://news.google.com/rss?hl=ja&gl=JP&ceid=JP:ja"
```
Бот сам перекладе заголовки й підсумки українською.

---

## Локальний запуск на Windows (для тесту або налагодження)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
# Заповніть GEMINI_API_KEY у файлі .env
python -m src.main --dry-run
```
Готовий перегляд збережеться в `output\digest.html`, `output\digest.txt` і `output\digest_telegram.txt`.

Запуск автотестів:
```powershell
python -m unittest discover -s tests -v
```
