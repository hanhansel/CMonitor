<a id="top"></a>

<div align="center">

# **Cmonitor**

<b><ins>A self-hosted CCTV monitoring web app that checks every NVR, camera and hard disk on a network and turns problems into reports and tickets</ins></b>

</div>

<br>

<details open>
<summary><b>Table of Contents</b></summary>

1. [Project Overview](#project-overview)
2. [Tech Stack](#tech-stack)
3. [How It Works](#how-it-works)
4. [Skills Learned](#skills-learned)
5. [Challenges and Solutions](#challenges-and-solutions)
6. [Project Structure](#project-structure)
7. [Extra Things](#extra-things)
8. [Credits and Contact](#credits-and-contact)

</details>

---

## <ins>Project Overview</ins>

Cmonitor is a Windows-hosted Flask web app that polls Uniview and Hikvision NVRs over their HTTP APIs, records the status of every camera and hard disk with a fresh snapshot, and builds weekly and daily reports, incident tickets and Excel exports from the results.

### ▸ Problem
Checking a CCTV installation by hand means logging in to every NVR, opening every channel and writing the results down, which takes hours once there are dozens of sites. Cameras that are "online" but show a black or frozen picture, and disks that are slowly failing, are easy to miss. Without a history, nobody can tell how long a camera has been down or whether it was already reported.

### ▸ Objectives
- *Scan every NVR in one click* and store camera status, HDD health and a snapshot per camera
- *Detect problems automatically*, including cameras that report online but return no picture
- *Keep a history* so weekly and daily reports, tickets and Excel exports come from the same data
- *Reach NVRs that are only accessible through a VPN* running on another PC
- *Package it as a normal Windows program* with an installer, a control panel and backups

### ▸ Context
A personal study project, built and tested against real Uniview and Hikvision NVRs. It started as a way to learn full-stack web development with Flask and PostgreSQL and grew into a complete Windows application, including a desktop control panel, an installer and a small relay program for networks behind a VPN.

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>Tech Stack</ins>

> The tools I **used** and what I used them **for**.

| Category | Tool | What I Used It For |
|:---|:---|:---|
| **Language** | `Python`, `SQL` | The web app, the NVR polling, the relay and the control panel |
| **Framework** | `Flask`, `Werkzeug`, `Flask-Login`, `Flask-WTF` | Routes split into blueprints, the embedded HTTP server, login sessions and forms |
| **Frontend** | `Jinja2`, `HTML`, `CSS`, `JavaScript`, `Bootstrap`, `jQuery`, `SortableJS`, `Flatpickr` | The dashboard, report pages, drag-and-drop ordering and time pickers |
| **Data / Storage** | `PostgreSQL`, `SQLAlchemy`, `Flask-SQLAlchemy`, `psycopg2` | Devices, status history, HDD history and tickets |
| **Data Processing** | `openpyxl` | Excel exports per site and per year, with embedded snapshots |
| **AI / ML** | `OpenCV` | Optional live view with person detection |
| **Desktop** | `Tkinter` | The server control panel and the relay window |
| **Infra / Deployment** | PyInstaller, Inno Setup, Windows Task Scheduler | Building the executables, the installer, and starting the server at boot without a login |
| **Libraries** | `requests`, `cryptography`, `Pillow`, `smtplib`, `http.server` | Digest-auth calls to the NVRs, encrypted stored passwords, thumbnails, ticket emails and the relay server |
| **Tools** | Git | Version control |

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>How It Works</ins>

> One click on **Update Manual** → every NVR is polled in parallel → results are stored → reports, tickets and emails are built from the history.

```
Update Manual → NVR APIs (direct or through Cmonitor Relay) → Status + Snapshots + HDD → PostgreSQL → Reports / Tickets / Excel / Email
```

1. **Scan.** The server polls every NVR in parallel with HTTP Digest authentication. It reads the channel status, then takes snapshots one at a time per NVR, because NVRs drop requests when too many arrive at once. Failed snapshots are retried once with a longer timeout.
2. **Classify.** A camera that the NVR reports as online but that returns no picture is marked as *CTP* instead of plain online, so a black or frozen camera still shows up as a problem.
3. **Store.** Each scan writes the current status and a dated history row for every camera and disk, so reports always come from stored data and not from a live call.
4. **Report.** Weekly and daily camera and HDD reports, ticket rules and Excel exports all read the same history through shared helpers, so the page and the exported file always match.
5. **Notify.** New tickets are collected into a summary email sent over SMTP.
6. **Relay.** When the NVRs are only reachable through a VPN on a laptop, the server sends its requests through **Cmonitor Relay** on that laptop. The relay only forwards GET requests from the paired server, streams the answers back unchanged and stores no NVR passwords.

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>Skills Learned</ins>

> What this project taught me, technically and beyond.

- **Integrating with hardware APIs:** Talking to two NVR brands over HTTP Digest auth, parsing their JSON and XML answers, and handling devices that are slow, overloaded or return partial data.
- **Backend design with Flask:** Splitting a growing app into blueprints and shared modules, and keeping one source of logic for both the web pages and the Excel exports.
- **Relational data modelling:** Designing current-status and history tables in PostgreSQL with SQLAlchemy so reports can be rebuilt for any date.
- **Concurrency:** Using thread pools to scan many NVRs at once while limiting the load on each single device.
- **Networking:** Building a small authenticated relay with the standard library, including streaming, timeouts, address filtering and Windows routing when a VPN overlaps the local network.
- **Security basics:** Encrypting stored device and SMTP passwords, hashing user passwords, and keeping secrets out of the repository.
- **Packaging Windows software:** Turning a Python web app into an installer with PyInstaller and Inno Setup, plus a background mode that runs at boot through Task Scheduler.
- **Debugging from the field:** Turning vague reports like "the snapshots are black" into reproducible tests with fake NVR servers before changing the code.

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>Challenges and Solutions</ins>

> What went wrong, how I fixed it, and what I took away from the project.

Cameras marked online with no picture. Early scans requested all snapshots at once, and many NVRs answered some of them with timeouts, so healthy cameras looked broken while truly black cameras looked fine. I changed the scan to take snapshots one at a time per NVR, added one retry with a longer timeout, and stored the "online but no picture" result explicitly. The lesson was that embedded devices need to be treated gently, and that a result should be stored as a fact instead of guessed later.

NVRs that only a VPN laptop could reach. The server could not see sites that were only reachable through a VPN client on another PC. Instead of moving the whole app to that PC, I wrote a small relay that forwards the server's requests through the laptop's network, with pairing, a shared key, an address allow-list and streaming answers. I learned how much of networking is about deciding exactly what a component is allowed to do.

Running without anyone logged in. The server had to start after a power cut even if nobody signed in to Windows. I added a background mode started by Task Scheduler as the SYSTEM account, with lock and stop files so the control panel can still see and stop it. This taught me to design for the machine being restarted without warning.

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>Project Structure</ins>

```
CMonitor/
├── apps/
│   ├── authentication/     # login, accounts, password hashing, access switch
│   ├── home/               # routes, NVR polling, reports, tickets, exports, relay link
│   ├── static/assets/      # CSS, JavaScript and fonts for the dashboard
│   └── templates/          # Jinja2 pages, layouts and shared partials
├── run.py                  # control panel, first-run setup and the web server
├── cmonitor_relay.py       # Cmonitor Relay (standalone, standard library only)
├── run.spec                # PyInstaller build for the main app
├── relay.spec              # PyInstaller build for the relay
├── cmonitor_installer.iss  # Inno Setup installer script
├── seed_test_data.py       # wipes the database and fills it with sample data
├── factory_reset.py        # wipes the database and recreates empty tables
├── requirements.txt
├── BUILD.md                # full build, relay, start-at-boot and config.ini guide
└── README.md
```

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>Extra Things</ins>

> Project-specific details.

<details>
<summary><b>Getting Started</b></summary>
<br>

```bash
# 1. Clone
git clone https://github.com/hanhansel/CMonitor.git
cd CMonitor

# 2. Install
pip install -r requirements.txt

# 3. Run
python run.py
```

**Requirements:** Windows 10 / 11, Python 3.13, and PostgreSQL 16 with an empty database named `cmonitor_db`.

The first start asks for an admin account and the PostgreSQL password. Click **Nyalakan Server** in the control panel, then open http://localhost:5001. The user interface is in Indonesian.

Building the executables and the installer, the relay, start-at-boot mode and every `config.ini` option are described in [`BUILD.md`](BUILD.md).

</details>

<p align="right">(<a href="#top">back to top</a>)</p>

---

## <ins>Credits and Contact</ins>

**Acknowledgements:** The project started from the AppSeed Flask Datta Able starter, which provides the dashboard layout and the authentication skeleton. The password hashing approach was inspired by an article on [vitoshacademy.com](https://www.vitoshacademy.com/hashing-passwords-in-python/).

**License:** Personal use only.

**Author:** **Hansel Sebastian**

**Contact:** [GitHub](https://github.com/hanhansel) · [LinkedIn](https://linkedin.com/in/hansel-sebastian-5a19b8245)

<p align="right">(<a href="#top">back to top</a>)</p>
