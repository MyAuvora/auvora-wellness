# Connecting email and texting

Until these steps are done, client messages, group messages from Ask Auvora and the
morning briefing are saved in the CRM but not sent. Settings → **Email and texting**
shows what is connected.

## 1. Email (Resend)

1. Create an account at <https://resend.com> (free tier: 3,000 emails/month).
2. **Domains → Add domain** → `wellness.myauvora.com`.
3. Add the DNS records Resend shows (SPF/MX and DKIM `TXT`, optional DMARC) in the
   myauvora.com DNS (Squarespace Domains). Wait until Resend marks the domain *Verified*.
4. **API Keys → Create API key** with *Sending access*.

## 2. Texting (Twilio)

1. Create an account at <https://www.twilio.com> and upgrade it (trial accounts can only
   text verified numbers).
2. **Phone Numbers → Buy a number** with SMS capability.
3. **Messaging → Regulatory compliance → A2P 10DLC**: register the brand (legal name,
   EIN, address) and a campaign. US carriers block unregistered traffic; approval takes days.
4. Create a **Messaging Service**, add the number to it, and attach the A2P campaign.
   Its SID starts with `MG`.
5. In the Messaging Service → **Integration → Incoming messages**, choose *Send a webhook*:
   `https://auvora-wellness-crm-api.fly.dev/api/v1/public/twilio/inbound`
   (STOP/START replies then update the client's texting consent automatically).
6. Copy the **Account SID** and **Auth Token** from the Console home page.

## 3. Turn sending on

Run from `backend/` (values never go in git):

```bash
flyctl secrets set -a auvora-wellness-crm-api \
  RESEND_API_KEY=re_... \
  COMMUNICATIONS_EMAIL_FROM='Auvora <notifications@wellness.myauvora.com>' \
  TWILIO_ACCOUNT_SID=AC... \
  TWILIO_AUTH_TOKEN=... \
  TWILIO_FROM_NUMBER=MG... \
  TWILIO_WEBHOOK_URL=https://auvora-wellness-crm-api.fly.dev/api/v1/public/twilio/inbound \
  COMMUNICATIONS_DELIVERY_MODE=live \
  COMMUNICATIONS_DISPATCH_INTERVAL_SECONDS=60
```

Either provider can be connected alone; the other channel keeps saving messages.
Optional: `BRIEFING_DELIVERY_HOUR` (studio-local hour, default 7).

The outbox and morning briefing run inside the backend, which currently stops when idle
(`min_machines_running = 0` in `backend/fly.toml`). Set it to `1` so messages and the 7am
briefing go out on time.

## 4. Check it

Settings → **Email and texting** → both show *Connected* → **Send test** to your own email
and phone.
