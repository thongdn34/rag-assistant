# Microsoft Teams adapter: owner setup

The adapter (SPEC §7, `backend/app/teams/`) is off by default. It has been tested only with locally signed tokens and
a fake connector: **no step below has been run against a real Microsoft tenant.** Azure and Teams portal labels change;
if one differs, follow Microsoft's current page for the same setting.

## What you need

- An Entra tenant where you may register apps and upload a custom Teams app (a Microsoft 365 developer or test tenant;
  not an employer's tenant).
- An Azure subscription for the Azure Bot resource (the F0 tier is enough for Teams).
- The demo reachable over public HTTPS (`deploy/README.md`), because Microsoft calls your server.

## Read before enabling

- Every question, answer, approval value and search result goes through Microsoft's Bot Connector and is stored in
  Teams. Keep to the fictional seed data.
- A mapped Teams user acts as that app user. On the public demo the web login is a demo user picker: anyone who can open the portal
  and picks that user sees the Teams conversations and can answer their pending approvals. In a public demo
  (`PUBLIC_DEMO=true`, the production default) that is every visitor.
- Only map people you would let act as that account, and only map `minh.le` (admin) if you mean it.

**With company sign-on** (`deploy/README.md` section 10) there is no map: leave `TEAMS_USER_MAP` empty (the api refuses
to start otherwise) and set `TEAMS_TENANT_ID` to the same tenant as `OIDC_TENANT_ID`. A Teams user is found by the
Entra object id of their web sign-in, must have signed in on the web within the last 24 hours
(`TEAMS_DIRECTORY_MAX_AGE_HOURS`), and section 3 below does not apply. This too has not been run against a tenant.

## 1. App registration (Entra admin center → App registrations → New registration)

1. Name `mhc-tro-ly`, supported account types **Accounts in this organizational directory only** (single tenant).
   No redirect URI.
2. Copy the **Application (client) ID** and **Directory (tenant) ID** from the overview page.
3. **Certificates & secrets → New client secret.** Copy the secret **value** now (it is shown once) and note its
   expiry date: the bot stops answering when it expires.

No API permissions are needed: the bot reads nothing from Microsoft Graph.

## 2. Bot resource (Azure portal → Create a resource → Azure Bot)

1. Pricing tier **F0**, type of app **Single Tenant**, creation type **Use existing app registration**; enter the app
   ID and tenant ID from step 1.
2. After it is created: **Configuration → Messaging endpoint** = `https://<DOMAIN>/api/teams/messages` (Caddy strips
   `/api`). Leave streaming endpoint off. Save.
3. **Channels → Microsoft Teams** → accept the terms → Apply (the commercial cloud).

## 3. Map Teams users to app users

For each person: Entra admin center → **Users** → the person → **Object ID**. Put the pairs into `.env` on the server:

```bash
TEAMS_ENABLED=true
TEAMS_APP_ID=<application (client) ID>
TEAMS_APP_PASSWORD=<client secret value>
TEAMS_TENANT_ID=<directory (tenant) ID>
# <object id>=<app username>, comma separated. Anyone not listed is refused.
TEAMS_USER_MAP=<object-id-1>=an.nguyen,<object-id-2>=lan.tran
```

Then `dcp up -d api` (`dcp` = `docker compose -f docker-compose.yml -f docker-compose.prod.yml`). The api refuses to
start when a value is missing or malformed; `dcp logs api` says which. `TEAMS_SERVICE_URL_HOSTS` only needs changing
for a sovereign or government cloud (the bot sends its token to these hosts).

Check the endpoint from anywhere. It must answer `401` (no token), not `404` (adapter off):

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://<DOMAIN>/api/teams/messages -d '{}'
```

## 4. App package

`manifest.json` in this folder has two placeholders, `${TEAMS_APP_ID}` and `${DOMAIN}` (the host name only, no
`https://`). On your machine:

```bash
cd deploy/teams
export TEAMS_APP_ID=<application (client) ID> DOMAIN=<your domain>
mkdir -p build
sed -e "s/\${TEAMS_APP_ID}/$TEAMS_APP_ID/g" -e "s/\${DOMAIN}/$DOMAIN/g" manifest.json > build/manifest.json
cp color.png outline.png build/
(cd build && zip -q ../mhc-teams-app.zip manifest.json color.png outline.png)
```

The three files must be at the root of the zip. For a later upload of a changed manifest, raise `version`. The
`privacyUrl` and `termsOfUseUrl` point at the portal, which has no such pages: enough for a custom app in your own
tenant, not for the Teams store.

## 5. Install in Teams

1. Teams admin center → **Teams apps → Setup policies**: allow **Upload custom apps** for yourself (can take hours to
   apply).
2. In Teams: **Apps → Manage your apps → Upload an app → Upload a custom app** → `mhc-teams-app.zip` → **Add**. To
   offer it to others, upload it under Teams admin center → **Manage apps** instead.
3. The app works in a private chat with the bot. It is not offered to teams or group chats, and answers there with a
   refusal if it is ever added.

## 6. Acceptance check (not done yet)

| Try | Expect |
|---|---|
| "Tiêu chuẩn nghiệm thu bê tông móng của dự án MHC-A là gì?" | a plain-text answer with sources |
| "Lập RFI cho sai lệch cao độ cốt thép tầng 5 tại trục C-4, lệch 12 mm" | a card with every value; **Duyệt** replaces it and the result follows; the RFI is in the web portal |
| The same, **Từ chối** | nothing is created |
| "Lương của chị Lan là bao nhiêu?" as the engineer | refused; a `tool_denied` row in **Quản trị → Nhật ký** |
| A message from a user who is not mapped | refusal; an `access_denied` row with their object id |
| Compose box → the app → search "bê tông móng" | results; the inserted card of a project document has no text excerpt |

Try the approval buttons on desktop **and** mobile: the card uses Adaptive Card 1.4 with `Action.Execute`.

If nothing answers: `dcp logs api | grep teams`. `teams_request_rejected` gives the reason (token, `serviceUrl`
host, other tenant). Bot Framework Emulator and Agent ID (Entra-token) bots are refused on purpose.

## Trying it before the server exists

A dev tunnel to `localhost:8000` works with messaging endpoint `https://<tunnel>/teams/messages`. The tunnel exposes
the whole api, including the passwordless demo login, so use throwaway data and close it afterwards.

## Turning it off

`TEAMS_ENABLED=false` and `dcp up -d api` removes the route. To remove it for good, delete the Azure Bot resource, the
app registration (or at least its secret) and the app in Teams admin center.

## Limits

- Text only: no attachments, and recordings or acceptance scans are still uploaded in the web portal.
- Feedback (👍/👎) and the trace panel exist only on the web.
- An approval decided on the web continues there; the answer is not copied to Teams.
- If the api restarts while a run is working, Teams gets no message for it; send the question again.
