# Connecting QuickBooks Online

Until this is set up, Settings → **QuickBooks Online** shows *Not set up yet*. Nothing is
sent to QuickBooks until a studio owner presses **Connect QuickBooks** and approves it.

## 1. Create the Intuit app (free)

1. Sign in at <https://developer.intuit.com> and create an app for **QuickBooks Online and
   Payments** with the **Accounting** scope (`com.intuit.quickbooks.accounting`).
2. Under **Keys & credentials**, add this redirect URI for both Development and Production:
   `https://wellness.myauvora.com/settings`
3. Copy the **Client ID** and **Client Secret**. Development keys connect to Intuit's free
   sandbox test companies; Production keys connect real companies (Intuit asks for an
   app questionnaire before issuing them).

## 2. Configure the backend (Fly.io secrets)

```bash
flyctl secrets set -a auvora-wellness-crm-api \
  QUICKBOOKS_CLIENT_ID=... \
  QUICKBOOKS_CLIENT_SECRET=... \
  QUICKBOOKS_ENVIRONMENT=sandbox \
  QUICKBOOKS_REDIRECT_URI=https://wellness.myauvora.com/settings \
  QUICKBOOKS_TOKEN_KEY="$(python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" \
  QUICKBOOKS_SYNC_INTERVAL_SECONDS=900
```

- `QUICKBOOKS_TOKEN_KEY` encrypts each studio's QuickBooks tokens in the database. Keep it
  stable: changing it disconnects every studio.
- `QUICKBOOKS_SYNC_INTERVAL_SECONDS=0` turns off automatic syncing; studios can still press
  **Sync now**.
- Switch `QUICKBOOKS_ENVIRONMENT` to `production` together with the Production keys.

## 3. What gets sent

| CRM record | QuickBooks record |
|---|---|
| Client on a paid sale | Customer (`First Last (abc123)`) |
| Paid invoice | Sales Receipt, numbered like the invoice, with a discount line and a "Sales tax collected" line |
| Succeeded refund | Refund Receipt (`R-<invoice number>`) from the first bank account |

- Sales are grouped under the items *Auvora memberships*, *Auvora packages*, *Auvora
  products and sessions* and *Auvora sales tax collected*, created on first sync in the
  "Services" (or first) income account. The accountant can point the sales tax item at a
  liability account in QuickBooks.
- Each record is sent once; re-syncing never duplicates. Only sales on or after the
  **Send sales from** date (default: the first of the month you connect) are sent.
- Disconnecting revokes access; records already in QuickBooks stay there.
