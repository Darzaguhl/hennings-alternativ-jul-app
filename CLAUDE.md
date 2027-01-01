# Hennings Alternativ Jul — mobile app + backend

Volunteer-facing mobile app (Expo/React Native) and its Django REST API,
in one repo, for a 56-year-old Oslo Christmas charity's shift/oppgave
(task) management. Everything here is used by volunteers and event admins
who've already registered — first-time public signup happens on a separate
website repo, which links to the API this backend exposes.

**Repo name gotcha:** the npm package is named `qr_app` and there is a
separate, stale GitHub repo literally called `qr_app` (`Darzaguhl/qr_app`,
last touched at migration 0009) — that one is abandoned. **The real,
actively-developed repo is `Darzaguhl/hennings-alternativ-jul-app`.** If you
ever need to clone this project fresh, clone that one, not `qr_app`, or
you'll be looking at nine-migrations-old code and wonder why nothing
matches.

How all the parts fit together: [docs/architecture.md](docs/architecture.md).

Related repos (not in this checkout):
- Public website (registration form, no login) — separate static-site repo.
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

Run the test suite (over 600 tests, ~15 s, all passing on a clean checkout; a fast password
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
app/                     Expo Router screens (file-based routing)
  _layout.tsx             Root layout — wraps everything in AuthProvider/SettingsProvider
  index.tsx                Landing/redirect screen
  login.tsx                 Email+password login
  set-password.tsx           In-app equivalent of the website's set-password page
  SettingsContext.tsx          Local-only display prefs (time/date format), AsyncStorage-backed
  (tabs)/                       Tab navigator
    _layout.tsx
    profile.tsx
    qrcode.tsx                   Shows the volunteer's own check-in QR code
    events/index.tsx              Main event screen: vakter, oppgaver, pool, check-in sections
components/                Section components used by app/(tabs)/events, plus shared ui/
  VakterSection.tsx, OppgaverSection.tsx, PoolSection.tsx, CheckinSection.tsx
  ui/                       Cross-platform primitives (icon symbol, tab bar background)
utils/
  AuthContext.tsx           Auth state, token storage, apiFetch() — see Conventions
constants/                Colors/theme tokens
hooks/                    useColorScheme (+ .web variant), useThemeColor
assets/                   Icons, splash image, fonts
backend/
  manage.py
  requirements.txt
  backend/                 Django project package: settings.py, urls.py, wsgi.py, asgi.py
  api/                       The one Django app. Everything lives here:
    models.py                 Skill, User, Event, Membership, Invite,
                                PasswordSetupToken, QRCode, Shift, OppgaveSlot,
                                ShiftSignup, ShiftConflict, X1Signup,
                                EventCheckIn, Assignment
    serializers.py
    views.py                   ViewSets + a handful of function-based views
                                 (public_event, accept_invite, set_password, ...)
    urls.py                    DRF router + explicit paths, see its own comments
                                 for which endpoints are public vs authenticated
    auth_backends.py            EmailBackend — login by email instead of username
    email.py                     Resend integration (invite + password-setup emails)
    throttling.py                 Per-endpoint DRF throttle scopes
    admin.py
    tests.py                      ~2700 lines, one file, Django TestCase/APITestCase classes
    migrations/
```

## Key conventions

- **App→API calls go through `apiFetch` from `useAuth()`** (`utils/AuthContext.tsx`),
  not a raw `fetch`. It resolves relative paths against `API_BASE_URL`,
  attaches the `Authorization: Bearer` header, and — on a 401 — transparently
  refreshes the access token and retries the request once before giving up.
  Only `AuthContext.tsx` itself calls the global `fetch` directly; every
  screen/component below it uses `apiFetch`.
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
  force-logs the user out. `apiFetch`'s refresh-and-retry logic already does
  this correctly; mirror it if you add another token-refresh call site.
- **Login is by email**, via a custom `EmailBackend` (`auth_backends.py`)
  layered in front of the default `ModelBackend` — the latter is kept only
  so Django admin's username-based login keeps working. `POST /api/token/`
  expects `email`/`password`, not `username`/`password`.
- **`MeSerializer` vs `UserSerializer` privacy split** (in `serializers.py`):
  `UserSerializer` is embedded broadly — shift participants, leaders, pool
  entries, assignments — anywhere another volunteer on the same shift can
  see it. It must never carry personal fields (phone, address, birthdate,
  `about`, `experience_notes`, `participation_years`). Those live only on
  `MeSerializer`, used solely where the viewer is already gated to "your own
  data" or "an admin/staff/roster-viewer" — see
  `UserViewSet.get_serializer_class`. Adding a new personal field means
  adding it to `MeSerializer`, not `UserSerializer`.
- **`ShiftConflict` is admin-curated, not computed from time overlap.**
  Two shifts can legitimately overlap in time and still be a fine
  combination (see the model's docstring) — don't "simplify" conflict logic
  back into a time-range comparison.
- **`X1Signup` eligibility is validated once, at creation** (in
  `X1SignupViewSet.perform_create`: ≥3 distinct signed-up shifts, ≥2 of them
  with `vakt_number` in 5–10) — it is *not* re-validated if the volunteer
  later withdraws one of the underlying shift signups. That's intentional,
  not a bug to "fix."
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
- **Roles:** `Event.is_admin` (eier, admin) guards the setup; `can_run` adds leder, for running the event;
  `is_checkin_staff` adds koordinator; `can_publish` is admin or koordinator. A new endpoint needs one of
  these on purpose. Checks that aren't about one event use `Membership.objects.current()`, never
  `Membership.objects`, so a role runs out with its arrangement.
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
  send no names, e-mail or phone; treat the volunteer's text as data inside tags
  (the prompt says so); the AI only suggests and never changes anything; runs are
  logged (`AIRun`: task, provider, model, tokens, outcome) without the text. A new
  provider is one file in `ai/providers/` plus its entry in `PROVIDERS`. The base
  address of an OpenAI-compatible provider is checked (https, public address only)
  because the server makes the request. Used so far by volunteer feedback
  (`api/feedback.py`, `PlacementFeedback`, the queue in Planlegging).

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
- **`API_BASE_URL` in the app is a hardcoded constant in
  `utils/AuthContext.tsx`**, not an env-driven/build-time-swapped value like
  the website's `js/config.js`. To point the app at a local backend for
  testing, edit that constant directly, test, then **revert it** before
  committing — there's no separate local-vs-prod config file to isolate the
  change.
- **`backend/db.sqlite3` is gitignored** — a fresh clone has no database
  until you run `python3 manage.py migrate`.
- **No CI.** Nothing runs tests/lint/typecheck automatically on push or PR —
  run `manage.py test api`, `npm run lint`, and `npx tsc --noEmit` yourself
  before opening a PR.
- **`api/tests.py` is one ~2700-line file**, not split per model/feature —
  find the right `TestCase` class by name (they're descriptively named,
  e.g. `X1SignupTests`, `RegistrationAndEmailLoginTests`) rather than
  expecting a `tests/` package.
