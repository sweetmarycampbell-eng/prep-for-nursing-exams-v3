# Production Deployment Checklist

## 1. Push the release to GitHub

- [ ] Review the final changes and push the production branch.
- [ ] Confirm `.env`, `.env.*` (except `.env.example`), `*.db`, `*.sqlite*`, and `data/` are excluded from the commit.
- [ ] Confirm no test credentials, Paystack keys, database files, or uploaded student data are tracked.
- [ ] Keep `.env.example` as a key-free variable-name reference only.

## 2. Create the Render service and persistent disk

- [ ] Create a Render **Starter web service** (listed at **$7.25/month**) with a **1 GB persistent disk** mounted at `/var/data`.
- [ ] Keep the configured start command: `gunicorn "app:create_app()" --workers 2 --threads 4 --timeout 60`.
- [ ] Keep the health check path set to `/healthz`.
- [ ] Set `DATA_DIR=/var/data`; SQLite and uploaded resources must be written under this mounted directory.
- [ ] Do not use the Render Free tier for production SQLite data: its filesystem is ephemeral and a restart or redeploy can wipe the database.

## 3. Set Render Environment Variables

Set these in the Render service environment. Use the dashboard's secret controls for credentials; do not commit their values.

| Variable | Production value |
|---|---|
| `FLASK_ENV` | `production` |
| `SECRET_KEY` | A unique, random value of at least 32 characters (Render-generated is suitable) |
| `DATA_DIR` | `/var/data` |
| `PUBLIC_BASE_URL` | `https://www.prepfornursingexams.com` |
| `ADMIN_EMAIL` | The initial administrator's email |
| `ADMIN_PASSWORD` | A unique strong password; avoid common/weak passwords and use at least 12 characters |
| `ADMIN_NAME` | The initial administrator's display name |
| `PAYSTACK_SECRET_KEY` | Paystack **test** secret initially; replace with live secret only after test verification |
| `PAYSTACK_PUBLIC_KEY` | Matching Paystack test public key, then matching live public key |
| `PAYSTACK_BASE_URL` | `https://api.paystack.co` |
| `REFERRAL_BONUS_DAYS` | `7` (or an explicitly approved integer) |
| `SMTP_HOST` | Your authenticated SMTP host |
| `SMTP_PORT` | `587` (or the port supplied by your SMTP provider) |
| `SMTP_USERNAME` | Your SMTP username |
| `SMTP_PASSWORD` | Your SMTP password or provider app password |
| `SMTP_FROM` | A verified sender address, e.g. `support@prepfornursingexams.com` |
| `RATELIMIT_STORAGE_URI` | A production-capable shared rate-limit store if running multiple instances; otherwise the configured in-process default |

- [ ] Verify the Render disk is mounted and writable before publishing paid content.
- [ ] Keep the test Paystack keys in place until the complete test checkout and webhook flow succeeds.

## 4. Secure the first administrator account

- [ ] Sign in using the configured initial administrator email and password.
- [ ] Open [`/account/security`](https://www.prepfornursingexams.com/account/security) and enable two-factor authentication.
- [ ] Store the recovery codes in an approved password manager; do not keep them in the repository or deployment logs.
- [ ] Confirm an examiner account cannot open admin-only revenue pages.

## 5. Point Squarespace DNS to Render

- [ ] At the Squarespace DNS panel, set the apex `@` **A** record to `216.24.57.1`.
- [ ] Set `www` **CNAME** to the Render-provided service subdomain.
- [ ] Remove conflicting old apex `A`, `AAAA`, and `CAA` records as needed so Render can validate the domain and issue TLS.
- [ ] Add both apex and `www` domains in Render, select the canonical `www` hostname, and wait for HTTPS certificate provisioning.
- [ ] Confirm HTTP redirects to HTTPS and the canonical hostname before enabling live checkout.

## 6. Configure Paystack

- [ ] In Paystack **Test Mode**, use the matching test public/secret key pair in Render.
- [ ] Set the webhook URL to `https://www.prepfornursingexams.com/webhooks/paystack`.
- [ ] Complete test purchases for TEAS 7, HESI A2, and the bundle; confirm order amounts, currency, expiry dates, callback ownership, and replay-safe webhook delivery.
- [ ] Confirm a referred student's first qualifying successful payment rewards the referrer exactly once.
- [ ] Switch Paystack to **Live Mode** only after test validation, then replace both Render keys together with the matching live key pair.
- [ ] Send a live-mode test transaction and confirm the student's Billing page and access gates update correctly.

## 7. Publish the initial study content

- [ ] Create and publish at least one free sample quiz for each track.
- [ ] Validate that free samples open for signed-in students without paid access, while paid exams remain locked until payment is verified.
- [ ] Prepare question imports using the current **CSV template** (23 standard columns plus 6 optional image columns) from the admin question-import page. Older 23-column files still work.
- [ ] Upload any images named in a CSV to the admin **Image library** before importing, and check free space on the data disk.
- [ ] Upload small batches first, inspect stems, answers, rationales, images, track assignments, and question types, then publish reviewed content.

## 8. Submit the sitemap

- [ ] Verify `https://www.prepfornursingexams.com/sitemap.xml` returns the public sitemap.
- [ ] Add the verified domain property in Google Search Console.
- [ ] Submit `https://www.prepfornursingexams.com/sitemap.xml` and resolve any crawl, canonical, or HTTPS errors.
