# Architecture

How the volunteer system for Hennings Alternativ Jul fits together. Details that change often live in
each repository's `CLAUDE.md`; this page is the overview.

## The parts

| Part | Repository | Built with | Used by |
|---|---|---|---|
| API and database | [hennings-alternativ-jul-app](https://github.com/Darzaguhl/hennings-alternativ-jul-app) (`backend/`) | Django, Django REST Framework, PostgreSQL | everything else |
| Admin dashboard | [hennings-alternativ-jul-admin](https://github.com/Darzaguhl/hennings-alternativ-jul-admin) | React, TypeScript, Vite, Tailwind | admins, check-in staff, leaders; wall tablets |
| Public website | [hennings-alternativ-jul](https://github.com/Darzaguhl/hennings-alternativ-jul) | plain HTML, CSS and JavaScript | people signing up |
| Phone app (not released yet) | [hennings-alternativ-jul-app](https://github.com/Darzaguhl/hennings-alternativ-jul-app) (root) | Expo, React Native | volunteers and leaders |

```mermaid
flowchart LR
    subgraph people [Who]
        S([Person signing up])
        V([Volunteer])
        A([Admin, staff, leader])
        T([Wall tablet])
    end
    W[Public website]
    P[Phone app]
    D[Admin dashboard]
    API[API<br/>Django]
    DB[(PostgreSQL)]
    FS[(File storage<br/>photos)]
    R[Resend<br/>e-mail]
    X[Expo<br/>push]
    AI[AI provider<br/>optional]
    ID[Entra External ID<br/>optional sign-in]

    S --> W
    V --> W
    V --> P
    A --> D
    T --> D
    W -- JSON over HTTPS --> API
    P -- JSON over HTTPS --> API
    D -- JSON over HTTPS --> API
    API --> DB
    API --> FS
    API --> R
    API --> X
    API --> AI
    API --> ID
```

The website, dashboard and app hold no data of their own: every rule is enforced by the API. Checks in a
client (greying out a vakt that can't be combined, say) are only there to help the person.

## Who gets in, and how

| Way in | What it gives | Used for |
|---|---|---|
| Login with e-mail and password (JWT) | what your role on the event allows | dashboard, app, returning volunteers on the website |
| Registration on the website | a session for the signup just made; a link to set a password by e-mail | first-time signup |
| «Min plan» link in an e-mail | that person's published placements, and a feedback form | volunteers without a password |
| Door screen link | the check-in code only | tablet at the entrance |
| MatServ screen link | one job (serving, kitchen or runner) | tablets during food service |

Roles are **per event**, not per person. They are memberships:

| Role | May |
|---|---|
| Eier (at most two) | everything; only an eier makes or removes eiere and admins |
| Admin | all a koordinator may, and set the arrangement up and give roles |
| Koordinator (`checkin_staff`) | run all the systems: signups, planning, publishing, check-in, the night, food, storage, booking and givers |
| Leder | their own oppgave; on the night see all of them, check people in and report incidents |

A leder, koordinator, admin or eier can be made oppgaveleder of an oppgave on a vakt. A role gives access only while
its arrangement is active, being prepared, or less than 90 days over; an eier's does not run out.
Everyone else sees only themselves (`backend/api/privacy.py`). The link tokens are stored as
hashes, expire, and can't be used as a login.

## The core data

```mermaid
erDiagram
    EVENT ||--o{ SHIFT : "has vakter"
    SHIFT ||--o{ OPPGAVE_SLOT : offers
    SKILL ||--o{ OPPGAVE_SLOT : "is the oppgave"
    USER ||--o{ MEMBERSHIP : "has a role"
    EVENT ||--o{ MEMBERSHIP : grants
    USER ||--o{ SHIFT_SIGNUP : "wishes for"
    OPPGAVE_SLOT ||--o{ SHIFT_SIGNUP : receives
    USER ||--o{ ASSIGNMENT : "is placed"
    OPPGAVE_SLOT ||--o{ ASSIGNMENT : holds
    USER ||--o{ CHECK_IN : arrives
    SHIFT ||--o{ CHECK_IN : "at"
    ASSIGNMENT ||..o| PUBLISHED_PLACEMENT : "told as"
```

Three things that look alike and are not:

- **Signup**: what a volunteer is willing to do.
- **Assignment**: where the organisers have placed them. A draft until published.
- **Published placement**: what the volunteer has actually been told.

Around the core: vaktleder signup, work packages (`WorkPackage`, `WorkTask`), help requests during a
vakt, staffing standards, MatServ (kitchens, dishes, serving stations, orders), stock, donors and the
food plan.

## The main flows

### From signup to showing up

```mermaid
sequenceDiagram
    actor V as Volunteer
    participant W as Website
    participant API
    actor A as Organiser
    participant D as Dashboard

    V->>W: pick vakter and oppgaver
    W->>API: register, then one signup at a time
    API-->>V: e-mail: set a password
    A->>D: place people (with suggestions)
    D->>API: assignments
    A->>D: publish
    D->>API: publish placements
    API-->>V: e-mail with «Min plan» link, and push
    V->>API: scan the door code (app)
    API-->>V: checked in, and where to go
```

The door code changes every 30 seconds and is checked by the server, so being logged in is not enough to
check in. Staff can also check someone in by hand.

### The newsletter

Somebody leaves an address on the website, gets an e-mail and presses «Bekreft»; only then does the API
add the address to a segment in Resend. The list is kept in Resend alone, where the letters are written and
sent and where people unsubscribe. It is off until `RESEND_CONTACTS_API_KEY` (a key with full access) and
`RESEND_NEWSLETTER_SEGMENT_ID` are set on the server. Volunteers and givers are not added by the system.

### MatServ (food refills)

```mermaid
stateDiagram-v2
    [*] --> ordered: serving station taps a dish
    ordered --> ready: kitchen
    ready --> delivered: runner
    ordered --> cancelled: serving station
    delivered --> [*]
    cancelled --> [*]
```

One open order per station and dish; asking again marks it urgent.

### The map of the house

The 3D map is one self-contained page, uploaded by an eier in the dashboard and kept in the database. It is
**never committed**: the repositories are public. The API adds what has been placed for the arrangement and
hands the page only to those who lead or run it, and to volunteers with an approved vakt; storage spots
are left out for volunteers. It is shown in a sandboxed frame or a web view, which gets no login: the
dashboard saves what the page says was changed.

The film for new volunteers is an ordinary file on the website (`video/frivillig.mp4`); the app plays the
same one.

### Øvelse (practice)

A practice event filled with invented volunteers, for rehearsing the dashboard and tablets. It cannot be
activated, and no e-mail or push is ever sent to its people.

## How it runs

Each repository deploys to Render on push:

| Branch | Environment |
|---|---|
| `main` | preprod |
| `production` | production, fast-forwarded from `main` |

Promote the backend first, then the dashboard, then the website, so that nothing calls an endpoint that
is not there yet.

- The API runs as **one gunicorn process with eight threads** (`backend/gunicorn.conf.py`). Request
  limits are counted in that process's memory. Code that checks and then saves locks a row first.
- **Request limits** follow the event's dates: see `backend/api/throttling.py`.
- **Live views poll** the API every few seconds; there are no websockets.
- E-mail for published placements and push notifications are sent from a background thread.
- `GET /health/` answers 200 when the API can reach the database.

## Where to look

| To change | Look in |
|---|---|
| Data and rules | `backend/api/models.py`, `views.py` |
| Who may see what | `backend/api/privacy.py` |
| Placing and suggestions | `backend/api/placement.py`, `staffing.py` |
| Publishing | `backend/api/publishing.py` |
| Check-in | `backend/api/checkin.py`, `checkin_code.py` |
| MatServ | `backend/api/matserv.py` |
| Map of the house | `backend/api/venue_map.py` |
| Dashboard requests and login | `src/api/client.ts` (dashboard repository) |
| Signup form | `js/signup.js` (website repository) |
