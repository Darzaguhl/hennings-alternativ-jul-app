# Azure sign-in: what to set up

One Microsoft Entra External ID tenant sits in front of **Google, Apple, Meta and an
e-mail code**. The website, the admin dashboard and the app all sign in against it, and
the backend only has to trust that one issuer (`api/social.py`, provider `entra`).

Core External ID is free for the first 50,000 monthly active users; add-ons such as SMS
codes are billed separately (we use e-mail codes, not SMS). Microsoft's portal changes
names and layout now and then: where this says "the redirect addresses Microsoft shows"
use what the portal shows on that page, not what is written here.

Secrets (client secrets, the Apple `.p8` key) go **only into the Azure portal**. Never
paste them into a chat, an issue or this repo.

## 1. Create the tenant
1. <https://entra.microsoft.com> → Entra ID → Overview → Manage tenants → Create → **External**.
2. Name: *Hennings Alternativ Jul*. Pick a domain name (this becomes the **subdomain**, e.g.
   `henningsalternativjul` → `henningsalternativjul.ciamlogin.com`). Region: Europe.
3. If it asks for an Azure subscription, link one. Nothing is billed for the core service
   at this size.
4. Note the **Tenant ID** (Overview page).

## 2. Register one app for all three clients
Applications → App registrations → New registration.
- Name: *Hennings login*. Account type: this organizational directory only.
- Add redirect addresses (Authentication → Add a platform):
  - **Single-page application** (website and dashboard): the preprod and prod addresses of
    the website and dashboard, plus `http://localhost:4173` and `http://localhost:5173` for
    local work. The exact paths are set when the clients are built; add the site roots for now.
  - **Mobile and desktop** (the app): `henningsalternativjul://auth` (the app's scheme).
- API permissions: Microsoft Graph → delegated `openid`, `profile`, `email`, then
  "Grant admin consent".
- Token configuration → add optional claims on the **ID token**: `email`, `given_name`,
  `family_name`, and `idp` if it is offered.
- Note the **Application (client) ID**.

## 3. The sign-up / sign-in flow
External Identities → User flows → New user flow → Sign up and sign in.
- Sign-in methods: **Email one-time passcode** (leave the social providers for step 4).
- Collect: Email address, Given name, Surname.
- Attach the app from step 2.

## 4. The providers (each needs its own developer account)
Add each under External Identities → All identity providers, then switch it on in the user flow.
- **Google**: Google Cloud console → APIs & Services → Credentials → OAuth client (Web).
  Enter the redirect addresses Microsoft shows on its Google page. Copy the client ID and
  secret into the portal.
- **Apple**: needs a paid Apple Developer account. Identifiers → a Services ID with "Sign in
  with Apple", then a Key for it (Team ID, Key ID, the `.p8` file). Enter the return address
  Microsoft shows on its Apple page. This is also what the App Store wants.
- **Meta (Facebook)**: developers.facebook.com → create an app → add Facebook Login → copy the
  App ID and secret into the portal. Meta may require the app to be reviewed before people
  outside your own team can use it. Meta does not always confirm that an e-mail address is
  real, so by default a Meta sign-in can only enter an account that is already linked (see below).

## 5. What to send me
Only identifiers, no secrets:
- the **tenant ID**, the **subdomain** and the **client ID**;
- once the flow works: run the user flow once with each method and open the resulting token
  at <https://jwt.ms> (Microsoft's token viewer; use a test account). Send me the decoded
  claims for each, with your own address blanked out. I need to see how the `idp` and
  `email` claims look to decide which methods count as having verified the e-mail.

## 6. Settings on Render (preprod first)
| Variable | Value |
|---|---|
| `ENTRA_TENANT_ID` | tenant ID |
| `ENTRA_TENANT_SUBDOMAIN` | the subdomain |
| `ENTRA_CLIENT_ID` | client ID |
| `ENTRA_TRUSTED_IDPS` | e.g. `google.com,apple.com`, set from the real tokens (step 5) |
| `ENTRA_LOCAL_EMAIL_VERIFIED` | `1` once an e-mail-code sign-in is confirmed to carry no `idp` claim |

With the last two empty nobody is matched to an existing account by e-mail: only an identity
that is already linked can sign in. That is deliberate, so a mistake here fails closed.

## Until this works there is no social sign-in
The old direct Google and Microsoft sign-in has been removed (backend, website, dashboard and app,
and their links to accounts). Until the Azure sign-in exists and the clients are built against it,
everyone signs in with e-mail and password, and those who had signed in with Google or Microsoft
can use «Glemt passord» to set one. Once Azure works, they sign in through it and are matched to
their account by e-mail (needs `ENTRA_TRUSTED_IDPS`, see above).

## Things to know
- Signing in with Google and later with Apple makes **two** Azure users for one person. The
  backend allows several Azure identities per account and ties them together by e-mail.
- Apple's "hide my e-mail" gives an address like `abc@privaterelay.appleid.com`. Our own
  e-mails (password setup, invites) only reach it if our sending domain is registered with
  Apple's private relay.
- Federated providers (Google, Apple, Meta) work through the browser sign-in page only. The
  e-mail code could be built natively inside the app later, but one browser sign-in for all
  of them is simpler, and is what the clients will use.
