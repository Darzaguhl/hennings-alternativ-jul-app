# Hennings Alternativ Jul — mobile app + backend

Volunteer-facing mobile app (Expo/React Native) and its Django REST API,
in one repo, for a 56-year-old Oslo Christmas charity's shift/oppgave
(task) management. The app is for volunteers and leaders who already have an
account. The backend also serves the public website's signup and «Min side»,
the admin dashboard and the shared screens at the event (door, wall, MatServ).

**Repo name gotcha:** the npm package is named `qr_app` and there is a
separate, stale GitHub repo literally called `qr_app` (`Darzaguhl/qr_app`,
last touched at migration 0009) — that one is abandoned. **The real,
actively-developed repo is `Darzaguhl/hennings-alternativ-jul-app`.** If you
ever need to clone this project fresh, clone that one, not `qr_app`, or
you'll be looking at nine-migrations-old code and wonder why nothing
matches.

How all the parts fit together: [docs/architecture.md](docs/architecture.md).

Related repos (not in this checkout):
- Public website (signup, and «Min side» where volunteers log in) — separate static-site repo.
- Admin dashboard (React/Vite) — separate repo, reachable via
  `ADMIN_DASHBOARD_URL`; this backend builds invite-email links to it.

## Stack

- **App**: Expo SDK 58 (React Native 0.88, React 19), TypeScript, file-based
  routing via `expo-router`. No web-only bundler config beyond Expo's
  defaults (no custom `metro.config.js`/`babel.config.js`/`eas.json`).
  Needs Node 22.13+, 24.3+ or 26 (not 23 or 25). Expo Go from the stores runs
  only the newest SDK, so staying current matters; on an iPhone it also needs
  `npx expo login` with the same account as the phone.
- **Backend**: Django 5.2 + Django REST Framework + `djangorestframework-simplejwt`
  (JWT auth), `django-cors-headers`, SQLite locally / Postgres in production
  via `dj-database-url` + `DATABASE_URL`, Resend for transactional email,
  WhiteNoise for static files, Gunicorn in production.

## Build / run / test commands (verified working)

### App (repo root)

```bash
npm install
npm run start      # expo start — Metro bundler, scan QR or press a platform key
npm run web         # expo start --web
npm run android      # expo start --android
npm run ios          # expo start --ios
npm run lint          # expo lint (ESLint, eslint-config-expo)
npx tsc --noEmit       # typecheck — no dedicated npm script, but this works and is clean
```

There is no app-level automated test suite (no Jest config, no `test`
script) — verification is manual, via the simulator/device or `expo start
--web`.

`npm run lint` reports no errors, only warnings (mostly
`react-hooks/set-state-in-effect`, set to warn in `eslint.config.js`). Treat a
new error, or a warning on lines you changed, as a regression.

### Backend (`backend/`)

```bash
cd backend
python3 -m venv venv           # create the venv INSIDE backend/, not the repo root (see Gotchas)
source venv/bin/activate
pip install -r requirements.txt
python3 manage.py migrate
DJANGO_SECRET_KEY=dev python3 manage.py runserver 8000
```

Run the test suite (about 1250 tests, under a minute, all passing on a clean checkout; a fast password
hasher is used for tests only, see the end of `backend/settings.py`):

```bash
DJANGO_SECRET_KEY=dev python3 manage.py test api --verbosity 2
```

Check for missing/uncommitted migrations before opening a PR that touches
`models.py`:

```bash
DJANGO_SECRET_KEY=dev python3 manage.py makemigrations --check --dry-run
```

`DJANGO_SECRET_KEY` has an insecure local-dev fallback baked into
`settings.py`, so omitting it still works — set it explicitly in CI-like
contexts anyway since that's the pattern the rest of the settings file
uses (env var with a documented-unsafe-for-prod fallback).

## Folder structure

```
app/                        Expo Router screens (file-based routing)
  _layout.tsx                 Root layout: fonts, splash screen, AuthProvider
  index.tsx                   Splash, then «I dag» or login
  login.tsx                   E-mail and password, or social sign-in
  set-password.tsx            In-app equivalent of the website's set-password page
  complete-profile.tsx        Asked once after a first social sign-in
  (tabs)/                     Signed-in screens; wraps them in EventProvider
    events/index.tsx            «I dag»: one's own vakter and oppgaver, check-in, pause and bytte
    vakter.tsx                  «Vakter»: sign up, choices in priority, asking to be taken off
    team.tsx                    «Team»: a leader's own people (tab only for oppgave leaders)
    drift.tsx                   «Drift»: bemanning nå, «Hent hjelp», hendelser, check-in code, pool
    profile.tsx                 Profile, Frivilligkortet, «Julene dine», hotel, «Slett konto»
    historie.tsx, kart.tsx, lager.tsx   «Julene dine» (what one has done, and achievements), the house map,
                                photographing a gift
components/                 Sections used by the screens; ui/kit.tsx has the shared pieces
                            (Screen, Card, Button, Badge, EmptyState, text styles)
utils/                      AuthContext (login, apiFetch), EventContext (active event and what
                            the viewer may see), useLive (the running vakter), push,
                            useAlertTap, types, format, tagColours
constants/theme.ts          The palette and fonts
assets/                     Icons, splash image, fonts
docs/                       architecture.md, azure-login-setup.md
backend/
  manage.py, requirements.txt, gunicorn.conf.py
  backend/                  Django project package: settings.py, urls.py, wsgi.py, asgi.py
  api/                      The one Django app. models.py, serializers.py, views.py and
                            urls.py are the core; most features have a module of their own
                            (live, help, incidents, placement, publishing, work, matserv,
                            crm*, donor_*, signup_mail, ...) whose docstring says what it is
    ai/                       Everything that asks an AI (see Conventions)
    privacy.py                Who may see whose details
    tests.py, tests_*.py      Django TestCase/APITestCase classes, mostly a file per feature
    migrations/
```

Left over from the Expo starter and not part of the app's screens: `components/ExternalLink.tsx`,
`HelloWave.tsx`, `ThemedText.tsx`, `ThemedView.tsx` (the last two only on the not-found page),
`hooks/` and `constants/Colors.ts`. Build new UI from `ui/kit.tsx` and `constants/theme.ts`.
The app is for what happens at the event; setting up arrangement, vakter and oppgaver belongs in
the admin dashboard.

## Key conventions

- **App→API calls go through `apiFetch` from `useAuth()`** (`utils/AuthContext.tsx`),
  not a raw `fetch`. It resolves relative paths against `API_BASE_URL`,
  attaches the `Authorization: Bearer` header, and — on a 401 — transparently
  refreshes the access token and retries the request once before giving up.
  Only `AuthContext.tsx` calls the API with the global `fetch`; every
  screen/component below it uses `apiFetch` (`utils/appendPhoto.ts` uses `fetch` on
  web only to read a local picture back).
- **Token storage is platform-split**: native (iOS/Android) uses
  `expo-secure-store` (Keychain/Keystore-backed); web (`expo start --web`,
  used for local testing) falls back to `AsyncStorage`, since there's no
  secure-enclave equivalent in a browser. Both are wrapped behind the same
  `tokenStorage` interface in `AuthContext.tsx` — don't call
  `SecureStore`/`AsyncStorage` directly from elsewhere for tokens.
- **JWT refresh tokens rotate and blacklist on use** (`SIMPLE_JWT` in
  `settings.py`: 1h access / 14d refresh, `ROTATE_REFRESH_TOKENS` +
  `BLACKLIST_AFTER_ROTATION`). Any client-side refresh flow must persist the
  *new* refresh token returned from `/api/token/refresh/`, not just the new
  access token — reusing the old refresh token after rotation fails and
  force-logs the user out. So does refreshing twice at once: every request that
  gets a 401 shares one renewal (`renewAccess` in `AuthContext.tsx`), so don't
  add a second place that calls `/api/token/refresh/`. Only a refusal logs out;
  no network or a 429/502/503/504 keeps the login.
- **Login is by email**, via a custom `EmailBackend` (`auth_backends.py`)
  layered in front of the default `ModelBackend` — the latter is kept only
  so Django admin's username-based login keeps working. `POST /api/token/`
  expects `email`/`password`, not `username`/`password`. The app also offers
  sign-in through Microsoft Entra External ID (`social.py`, `social_views.py`)
  when the server says it is set up; see [docs/azure-login-setup.md](docs/azure-login-setup.md).
- **Who sees what about a person is decided in `privacy.py`.** Eiere, admins and
  koordinators see everyone; ledere and oppgave leaders see their own team, without
  address, birthdate or `about`; everyone else only themselves. The exception is the
  check-in search (`/api/users/?door=1`, any role): every name and e-mail, nothing else. `UserSerializer` is embedded broadly (participants, leaders, pool,
  assignments) and blanks everything but the name for a viewer who may not see that
  person. Phone, address, birthdate, `about` and `participation_years`
  live only on `MeSerializer` (see `UserViewSet.get_serializer_class`). The profile
  picture is on `UserSerializer` and left out for a viewer who may not see the
  person; those on an oppgave also get their oppgaveleder's (`leader_cards`). Anyone
  may upload their own, an admin may only remove one (`photos.py`), and initials
  (two at most) stand in (`components/Avatar.tsx`). A new
  personal field goes on `MeSerializer`, not `UserSerializer`, and needs a decision
  on whether a team's leader may read it.
- **`ShiftConflict` is admin-curated, not computed from time overlap.**
  Two shifts can legitimately overlap in time and still be a fine
  combination (see the model's docstring) — don't "simplify" conflict logic
  back into a time-range comparison.
- **`X1Signup` eligibility is validated once, at creation** (in
  `X1SignupViewSet.perform_create`, with the numbers set per event: `x1_min_shifts`,
  `x1_min_core_shifts`, `x1_core_first`, `x1_core_last`; default at least 3 vakter,
  2 of them vakt 5–10) — it is *not* re-validated if the volunteer later withdraws
  one of the underlying shift signups. That's intentional, not a bug to "fix."
- **`Event.year_label`** is the one shared way to group history/participation
  by year (falls back to the event's title when it has no `date` set). Reuse
  it — don't reimplement year-grouping logic elsewhere; multiple places
  (`oppgave_history`, `MeSerializer.participation_years`) depend on it
  producing the same grouping.
- **Sensitive unauthenticated endpoints are throttled per-endpoint**
  (`throttling.py` + `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`). There are two
  kinds. A limit per **network address** is shared by everyone on the venue's
  wifi, so it is low on ordinary days and higher (`<scope>_busy`) on the event's
  days: 3 days before the active event's first vakt to the day after its last
  (registration: also while signup is open). A limit per **account** (login:
  e-mail and address; password link: e-mail) is the same all year. Counters are
  in memory. "Address" means Cloudflare's `CF-Connecting-IP` (`ClientAddressMixin`;
  give every new per-address limit that mixin). The rest of the API relies on `IsAuthenticated` and isn't
  separately throttled. A new public endpoint should probably get its own scope.
- **Roles are a ladder**; each can do what the ones below can. **Eier and admin** set the arrangement up and give roles
  (`Event.is_admin`), and erase or delete people. **Koordinator** (`checkin_staff` in the code) runs all the systems:
  påmeldinger, planning, publishing, innsjekk, Drift, matplan, lager, booking, givers, and everything about the
  volunteers (`Event.can_run`). **Leder** has their own oppgave before and during a vakt, and also sees every oppgave
  on the night, checks people in and reports hendelser (`Event.is_checkin_staff`: koordinator and up, plus leder). It is
  never a right to change an oppgave one doesn't lead. A leder also sees who is placed on every vakt and may give
  anyone there a vurdering («Bra» or «Bekymring») or a ★, but reads only their own; eiere, admins and koordinators may
  too and read all. A new endpoint needs one of these
  on purpose. Checks that aren't about one event use `Membership.objects.current()`, never `Membership.objects`, so a
  role runs out with its arrangement.
- **Requests run side by side** (`gunicorn.conf.py`: one process, eight
  threads). Code that reads, decides and then saves must lock a row first
  (`select_for_update(no_key=True)` inside `transaction.atomic`) or rely on a
  database constraint and catch `IntegrityError` inside its own `atomic` block.
  Signup locks the person, then the oppgave; placing and check-in lock the vakt.
  SQLite ignores these locks, so local tests can't show a missing one.
- **Env vars follow an `or`-not-`.get(default)` pattern for optional
  secrets** (`RESEND_API_KEY`, `RESEND_FROM_EMAIL`) — a platform env var
  that's set-but-blank still satisfies `os.environ.get(key, default)`'s
  "key exists" check and silently wins over the default with `""`. Using
  `os.environ.get(key) or default` treats blank the same as unset. Follow
  this pattern for any new optional secret/URL setting.

- **Anything that asks an AI goes through `backend/api/ai/`, never a direct
  SDK call from a view.** A *task* (`ai/tasks.py`) is: a pydantic schema for the
  answer, a system prompt, `user(context)` building the text sent, `clean()`
  checking the answer against what the caller knows, and `data_sent`, a plain list
  of what leaves the server (the dashboard shows it). Register it in `TASKS`, call
  `run_task(event, "name", context)`; it raises `AIError` if the AI is off, has no
  key, refuses or fails, and the caller must carry on without a suggestion. The
  provider (Claude through the official `anthropic` SDK, or any OpenAI-compatible
  endpoint over plain HTTPS) and model are per-event settings, chosen in the
  dashboard (Arrangement → AI); **keys only in env vars** (`ANTHROPIC_API_KEY`,
  `AI_OPENAI_COMPATIBLE_API_KEY`), never in the database. Rules every task follows:
  send as little as will do and list it in `data_sent`; treat other people's text as
  data inside tags (the prompt says so); runs are logged (`AIRun`: task, provider,
  model, tokens, outcome) without the text. Some tasks do send personal data: the
  mail tasks send the message text (which may hold names and contact details the
  sender wrote) and sometimes a first name or the giver's name, the artist lookup
  sends the act's name, and the lager photo sends the picture. The AI suggests and a
  person acts, with one exception: where an event sets signup mail to «selvstendig»,
  `signup_mail.py` carries out clear avmeldinger and single swaps itself (told to the
  volunteer, and undoable). A new
  provider is one file in `ai/providers/` plus its entry in `PROVIDERS`. The base
  address of an OpenAI-compatible provider is checked (https, public address only)
  because the server makes the request. Used by volunteer feedback (`feedback.py`),
  the donor and signup inbox (`donor_inbox.py`, `signup_mail.py`), the artist lookup
  (`artist_lookup.py`) and the lager photo (`views.py`).

- **«Min plan» links (`api/plan_link.py`, `PlanLink`).** Each «Din plassering» e-mail
  carries a secret link to the website's `min-plan.html#<token>` (the token is in the
  fragment, so no server or log sees it). Only a hash is stored; several links per
  person can be valid at once (each e-mail gets its own, the 10 newest are kept) and
  all expire a week after the last vakt. `GET /api/plan/` and `POST /api/plan/feedback/`
  take `Authorization: PlanLink <token>` and do nothing else: **it is not a login**, so
  never let this scheme authenticate any other endpoint. It shows only that person's
  published placements (`publishing.told`), never who leads them, and feedback goes
  through the same `feedback.submit` as the app's. Each placement also carries the oppgave's
  `Skill.instructions` (what the volunteers on it should do, written by an admin). That text is
  readable by anyone with a link, so it is kept off the unauthenticated `public_skills`
  catalogue (`PublicSkillSerializer`): never add it there, and never put contact details in it.

- **Staffing numbers (`staffing.table`).** One minimum and target per oppgave for every vakt (the `medium` rows,
  with the oppgave's own priority). Only with `Event.use_staffing_profiles` (off by default) do the vakt profiles
  Lav/Middels/Høy count; the rows for them are kept either way.
- **Registration open or closed (`Event.signups_open`).** Two optional times, and a switch
  (without a closing time it closes when the event is over: `signups_end_at`)
  (`signups_manual`, written as `set_signups_open`). The switch wins until the next of the two times is reached
  after it was used; changing a time hands control back to the times. The dashboard picks day and month only
  and takes the year from the event's date.
- **Read and done (`feedback.handle`, `feedback.mine`).** A planner answers, or marks it «Ferdig». With
  `Event.feedback_tell_read` on, «Ferdig» without an answer sends word that it has been read, once, to «Beskjeder»
  and the app, never by e-mail. The volunteer sees what they wrote, «Lest» and the answer (`feedback` on
  `my-schedule` and `/api/plan/`); never `handled_note` or the AI's sorting. A tilbakemelding never changes a
  signup, so the forms say how to take oneself off a vakt.
- **Answering a tilbakemelding (`feedback.reply`).** Whoever may read one may answer it, once; the answer goes
  by e-mail and to «Beskjeder» (`notices.tell_reply`) and marks it handled. `handled_note` stays internal. The
  volunteer's profile shows what they have written (`GET /api/users/{id}/feedback/`) to eier, admin and
  koordinator. Save a `PlacementFeedback` with `update_fields`, so a late AI sorting cannot wipe an answer.

- **Arbeidspakker (`api/work.py`, `WorkPackage`, `WorkTask`).** A practical job that is part of the vakter
  (rigging, setting up, taking down), done by the volunteers on one oppgave and led by its leader. It can
  **span several vakter** (`shifts` is many-to-many; carrying one over is adding a vakt) and points at the
  oppgave itself (`skill`), not at a vakt's slot, since each vakt has its own. Empty `skill` = the whole vakt
  (staff's). Status (open / in_progress / done), lateness and «nobody answers for it» are **worked out**, never
  stored. Staff manage everything; a leader manages the packages on an oppgave they lead and ticks off tasks
  they lead or own; whoever may not see one gets a 404. Keep `visible_to` and `can_see` in step, and pass
  `is_staff` down when serializing a list (a per-package lookup was 21 queries for ten packages).

- **Øvelse (`api/rehearsal.py`, `Event.is_rehearsal`).** A practice event with invented volunteers, built around
  "now" (one vakt just over, one running, the rest coming), so the organisers can try planning, publishing,
  check-in, «Hent hjelp» and arbeidspakker before the real days. Its safety is layered, and each layer is tested
  (`tests_rehearsal.py`): the invented people have addresses ending `@ovelse.invalid` (reserved, never real) and
  **`email.py` and `push.py` refuse such addresses themselves**, whatever event they were reached from, so a new
  send path must go through those functions or call `rehearsal.is_invented`; an øvelse can never be activated
  (so the website and app never show it) and can't be the template for a real event's arbeidspakker; the roster
  (`/api/users/`) leaves the invented people out unless `?rehearsal=1`; removing it deletes only users with that
  domain. Publishing in an øvelse sends nothing and returns `practice_links` (each person's message and «Min
  plan» link) instead. One at a time; «Start på nytt» rebuilds it. It reuses the real oppgave catalogue and
  adds nothing to it. Anything new that lists people or events across events must decide what an øvelse does.

- **Short names (`api/names.py`).** For name tags and printed lists: the first name in full and only as much of
  the last name as it takes to tell apart everyone with that first name, **worked out across everyone in the
  event** (signed up, placed or checked in), not per list, so a person has one name everywhere. Everyone in a
  clash gets the same number of letters («Johan And», «Johan Ans»); a last name that starts another stays whole and
  the longer gets one more letter; identical names are numbered. The planning board carries it as `short_name`
  on each person. Anything new that prints or labels people should use it rather than shortening names itself.

- **Pause and bytte during a vakt (`api/floor.py`, `FloorRequest`).** A volunteer who is there asks from the «Nå»
  card (`components/NowControls.tsx`): a pause, another oppgave with room, or another spot in the same oppgave. The
  oppgave's leader, or an eier, admin or koordinator, answers in Drift; a leader may also set a pause without being asked. **Someone on
  pause does not count as «på plass»** (`api/live.py`), and «Hent hjelp» won't move them. The spots are the posts
  saved on the house map for the oppgave (typed words when there are none). The system records no one's spot, so the
  volunteer names who they are changing with, **that person says yes first, then the leader**, and nothing moves in
  the data. Only the people involved and those who may answer see a request. Push needs a development or store
  build, so in Expo Go the screens refresh every 15 seconds instead.

- **MatServ (`api/matserv.py`, `Kitchen`, `Dish`, `ServingStation`, `StationDish`, `FoodOrder`, `MatScreen`).** Refills of
  food while it is served: a serving station taps a dish, the kitchen that makes it says it is ready in the cabinet,
  the runner says it is delivered (`ordered → ready → delivered`, or `cancelled`). One order is open per station and
  dish (a DB constraint); asking again only makes it urgent. Not the same as `FoodItem`/`PlanLine`, which is what is
  bought. The tablets are **never signed in**: each holds a secret link for one role (`MatScreen`, only a hash kept,
  expires, can be cut off), sent as `Authorization: MatScreen <token>` to `/api/matserv/screen/…`, like the door
  screens. A screen may only do its own role's tap and only on its own station's or kitchen's orders; that is
  tested (`tests_matserv.py`), so keep it that way when adding an action. The layout is saved whole
  (`PUT …/matserv/layout/`, new items carry any id that isn't an existing one) and refuses to remove what has open
  orders. The øvelse comes with a layout and orders.

## Deploy

Backend and app are deployed separately (not covered by anything in this
repo's tooling) — `ADMIN_DASHBOARD_URL` and `WEBSITE_URL` env vars on the
backend are how it builds cross-repo links (invite emails, password-setup
emails) for whichever environment it's running in.

**Push notifications** go out through Expo's push service (`backend/api/push.py`)
and only when the backend has `PUSH_ENABLED=1`; local runs and tests never send.
The app (`utils/push.ts`, called from `utils/AuthContext.tsx` after login) registers
its Expo push token at `/api/push-token/`. Getting a token needs an Expo project
id (`expo.extra.eas.projectId` in `app.json`, from `eas init`) and a real build
with push credentials; without them the app simply doesn't register, and nothing
else changes. Messages name the oppgave and vakt, never contact details.

**«Beskjeder»**: `push.notify` also keeps each message (`Message`), push on or off,
and the volunteer reads their own at `/api/users/me/messages/` (the app's
Beskjeder screen and «Min side»). So send anything a volunteer should be able to
find again through it, with `lines` for the whole text when it is e-mailed too.
Account e-mails (password, invitations) stay out: they hold secret links.

## Workflow

This repo uses **feature branches + PRs into `main`** (unlike the public
website repo, which pushes directly to `main`) — see the git log for the
pattern (`Merge pull request #NN from Darzaguhl/feature/...`). Branch,
commit, push, open a PR; don't push straight to `main`.

## Gotchas

- **Don't create a Python venv at the repo root.** `.gitignore` has
  `bin/`, `lib/`, `.venv/`, and `pyvenv.cfg` entries at the top level —
  leftovers from someone once running `python3 -m venv .` from the repo
  root instead of from inside `backend/`. Always `cd backend` first.
- **The app talks to preprod unless told otherwise.** `API_BASE_URL` in
  `utils/AuthContext.tsx` defaults to the preprod API; set
  `EXPO_PUBLIC_API_BASE_URL` to use another, e.g.
  `EXPO_PUBLIC_API_BASE_URL=http://localhost:8000 npm run web`.
- **`backend/db.sqlite3` is gitignored** — a fresh clone has no database
  until you run `python3 manage.py migrate`.
- **No CI.** Nothing runs tests/lint/typecheck automatically on push or PR —
  run `manage.py test api`, `npm run lint`, and `npx tsc --noEmit` yourself
  before opening a PR. (The one GitHub workflow only pings `/health/` to keep the
  database awake.)
- **Tests are spread over `api/tests.py` and many `api/tests_<feature>.py` files.**
  Add to the feature's file, or start one; `manage.py test api` runs them all.
