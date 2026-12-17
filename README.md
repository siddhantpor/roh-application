# <img src="frontend/static/images/logo.png" alt="Rays of Hope logo" width="64" /> Rays of Hope Application

[Rays of Hope](https://www.raysofhopeinc.org/) is a nonprofit organization dedicated to empowering youth to become leaders through community service. This application serves to assist the organization's admin members in coordinating volunteers and managing service hours.

Rays of Hope uses this application to organize volunteer events, track attendance, and verify community service hours. Volunteers can find events and keep a record of their service, while administrators manage membership, events, and hours approvals.

**Demo Link**: [https://rays-of-hope.onrender.com/](https://rays-of-hope.onrender.com/)

## What you can do

| Volunteers | Administrators |
| --- | --- |
| Browse events, view flyers and locations, and RSVP | Create and edit events, upload flyers, and view attendee lists |
| Check in and out with codes shared by event administrators | Manage check-in and check-out codes, then review, correct, approve, or reject recorded hours |
| View approved hours by date range and download a PDF service certificate | Review new membership requests and manage volunteer access |
| Read and react to Community Board posts and receive in-app notifications | Publish Community Board announcements with images and see who reacted |

New volunteers would create an account, verify their email, and enter their name. An administrator approves their membership before they can access volunteer features.

## Tech Stack

| Layer | Technology |
| --- | --- |
| Web interface | Jinja templates, HTML, CSS, and JavaScript |
| Application | Python and Flask |
| Database | PostgreSQL hosted on Neon |
| Authentication | Auth0 |
| Image storage | Cloudinary |
| Event location search | GeoAPIfy (Legacy: Photon) |
| Interactive Map | Leaflet |
| Hosting | Render |

<img src="docs/images/system-architecture.png" alt="System architecture Diagram" width="800"/>

## Run locally

You will need Python 3.14, a development PostgreSQL database, and Auth0 application credentials. To test flyer and Community Board uploads, you will also need Cloudinary credentials.

From the repository root, create a virtual environment and install the dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

If you do not already have a `.env` file, copy the [environment template](backend/.env.example) to the repository root.

```bash
cp backend/.env.example .env
```

For a fresh database, apply the [schema](backend/database.sql) once from the Neon SQL Editor or with `psql`.

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f backend/database.sql
```

Start Flask and open [http://localhost:5001](http://localhost:5001).

```bash
python backend/app.py
```

### Set up an administrator

To bootstrap the first administrator, add their email to `ADMIN_EMAILS` before they first sign in with that verified address. 

## Run tests

Install the development dependencies from the repository root. The following command runs the Flask and Python tests in the repository’s core suite.

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s backend/tests
```

The tests can also be run in the following commands:
```bash
coverage run --source=. --omit="tests/*,test_*.py" -m pytest
coverage html # and you can look at htmlcov/index.html for an interactive coverage report
```

## Future work

- Direct messaging between administrators and volunteers
- A separate account role for parents and legal guardians
- Canva integration for event flyers
- Google Calendar export for upcoming events

## Contributors

- Siddhant Porwal (Princeton Computer Science ’27)
- Lucy Wang (Princeton Computer Science ’27)
- Cindy Lin (Princeton Computer Science ’27)
- Chinmaya Saran (Princeton Computer Science ’28)
- Chinmayi Ramasubramanian (Princeton Computer Science ’28)
