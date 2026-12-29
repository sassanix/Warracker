
<div align="center">
    
<img src="https://github.com/user-attachments/assets/2132a842-4233-4d37-8fde-b2d23353ed76" width="100"/>

<h1><strong>Warracker</strong></h1>
<p align="center">
    <b>Open-source warranty tracker for individuals and teams.</b> <br/>
The easiest way to organize product warranties, monitor expiration dates, and store receipts or related documents.
</b>
</p>
</div>


<div align="center">
    
![GitHub stars](https://img.shields.io/github/stars/sassanix/Warracker)
![GitHub issues](https://img.shields.io/github/issues/sassanix/Warracker)
![GitHub license](https://img.shields.io/github/license/sassanix/Warracker)
![GitHub last commit](https://img.shields.io/github/last-commit/sassanix/Warracker)
![GitHub release](https://img.shields.io/github/v/release/sassanix/Warracker)
![GitHub contributors](https://img.shields.io/github/contributors/sassanix/Warracker)
[![Tests](https://github.com/sassanix/Warracker/actions/workflows/tests.yml/badge.svg)](https://github.com/sassanix/Warracker/actions/workflows/tests.yml)
[![Wiki](https://img.shields.io/badge/Wiki-Documentation-blue?logo=github)](https://github.com/sassanix/Warracker/wiki)
[![Discord](https://img.shields.io/badge/discord-chat-green?logo=discord)](https://discord.gg/PGxVS3U2Nw)
[![Ask DeepWiki](https://img.shields.io/badge/Ask_DeepWiki-AI_docs-blue)](https://deepwiki.com/sassanix/Warracker)

<p align="center">
  <img src="images/demo2.gif" alt="Warracker Demo" width="650">
</p>

</div>

⭐ If you find Warracker helpful, we’d truly appreciate a star on GitHub! Your support motivates us to keep improving and building great new features.

[![Support Warracker](https://img.shields.io/badge/Support-Warracker-red?style=for-the-badge&logo=github-sponsors)](https://buymeacoffee.com/sassanix)

## 🌟Overview

**Warracker** is a web-based application that simplifies the management of product warranties. It allows users to organize warranty information, monitor expiration dates, and securely store related documents.

Full guides live in the [Warracker Wiki](https://github.com/sassanix/Warracker/wiki): setup, the complete user guide, configuration, backup and restore, updating, reverse proxies, security, troubleshooting, and contributing.


## 🔑 Key Features

| **Feature**                      | **Description**                                                                                          |
| -------------------------------- | -------------------------------------------------------------------------------------------------------- |
| 🗃️ **Centralized Management**   | Track all your product warranties in one place                                                           |
| 🧾 **Detailed Records**          | Store purchase dates, durations, notes and team notes, expiry change history, multiple serial numbers, and product photos with thumbnail previews |
| 📄 **Document Storage**          | Upload receipts, invoices, and manuals securely                                                          |
| 🧾 **[Invoice OCR Scan](https://github.com/sassanix/Warracker/wiki/User-Guide#scan-the-invoice-first-ocr)** | Scan an invoice or receipt when adding a warranty and the form fills itself in: product, vendor, date, price, currency, model, and serial, with a review step before anything is saved. Multi-language OCR with all 21 Tesseract packs bundled, PDFs up to 5 pages, and scanning in the Edit form too |
| 📝 **[Warranty Claims](https://github.com/sassanix/Warracker/wiki/User-Guide#-claims)** | Manage warranty claims end-to-end with statuses, dates, resolutions, attached documents, and full lifecycle visibility |
| 🔔 **[Proactive Alerts](https://github.com/sassanix/Warracker/wiki/Notifications)** | Get alerts for upcoming expirations via email or 100+ push services (Discord, Slack, etc.) using Apprise — each threshold notifies once, never daily repeats |
| 🔍 **Quick Search and Filter**   | Search by product name, serial number, vendor, and more with real-time filtering, and organize with custom tags |
| 👥 **Multi-User & Global View**  | Multiple accounts with admin controls; authenticated users can view global warranty data with role-based permissions and add attributed team notes |
| 📤 **[Data Export/Import](https://github.com/sassanix/Warracker/wiki/User-Guide#-csv-import-and-export)** | Import/export warranty data via CSV or Backup ZIP (CSV + local invoices, manuals, photos, claim documents, and restore manifest), with [duplicate detection and merge choices](https://github.com/sassanix/Warracker/wiki/User-Guide#duplicate-detection-on-import) on import |
| 📑 **[Single-Warranty Export & QR Codes](https://github.com/sassanix/Warracker/wiki/User-Guide#-exporting-one-warranty-and-qr-codes)** | Export one warranty as PDF, Excel, CSV, or ZIP with its documents, print a QR label that links straight to it (Copy link and Download PNG included), and open warranties with the in-app Scan QR camera or image upload |
| ⚙️ **Customizable Settings**     | Configure currency, date formats, notification timing, and branding                                      |
| 📦 **Archiving**                 | Archive expired or unused warranties for better organization, while keeping records accessible when needed |
| 🔑 **[OIDC SSO](https://github.com/sassanix/Warracker/wiki/Authentication#-oidc-single-sign-on)** | Single sign-on with providers like Google, GitHub, and Keycloak                                          |
| 📊 **[Status Dashboard](https://github.com/sassanix/Warracker/wiki/User-Guide#-status-dashboard)** | Visual analytics and stats with charts, tables, and global/user views — including Total Value (in your default currency) and Archived summary cards, plus CSV export of the filtered view |
| 📦 **[Paperless-ngx Integration](https://github.com/sassanix/Warracker/wiki/Paperless-ngx)** | Store/manage documents directly in Paperless-ngx with file-level control                                 |
| 📖 **Localization Support**      | [Full multilingual UI with 21 languages](https://github.com/sassanix/Warracker/wiki/User-Guide#-languages), including Danish, RTL support, instant language switching, and native name display |


---

## Project Status

**Warracker is in active development.**
The essential features are reliable and ready for everyday use. Development is ongoing, with regular updates and improvements.

* ✅ Stable core for tracking, notification , and managing warranty documents, files
* ✅ Full support for self-hosted deployments
* ⚒️ Advanced enhancements are still being worked on
* ✍️ Your feedback and bug reports help shape the future of the app

## 📸Screenshots

**Home Page**

<img src="images/dashboard-grid-2026.png" alt="Warracker home page in grid view with a product photo on every card and every warranty status: Active, Expiring Soon, Expired, Void and Archived" />


**Status Dashboard**

<img src="images/status-dashboard-2026.png" alt="Warracker status dashboard with summary cards including Total Value and Void">

More screenshots, including the table view, the card menu, and dark mode, are in the [User Guide](https://github.com/sassanix/Warracker/wiki/User-Guide).


## 🛠️Technology Stack

*   **Frontend**: HTML, CSS, JavaScript
*   **Backend**: Python with Flask
*   **Database**: PostgreSQL
*   **Containerization**: Docker and Docker Compose
*   **Web Server**: Nginx

## 🗺️Roadmap

The current release is **1.1.1**. Planned work and the feature requests under consideration live on the [Roadmap](https://github.com/sassanix/Warracker/wiki/Roadmap) page in the wiki. Shipped work is in the [changelog](CHANGELOG.md) and the [releases](https://github.com/sassanix/Warracker/releases).

## 🚀Setup

### Prerequisites

*   Docker and Docker Compose installed on your system.

### Steps

```bash
mkdir warracker && cd warracker
curl -O https://raw.githubusercontent.com/sassanix/Warracker/main/Docker/docker-compose.yml
curl -O https://raw.githubusercontent.com/sassanix/Warracker/main/Docker/.env.example
mv .env.example .env
```

1. Fill in the required values in your `.env` file (database credentials, `SECRET_KEY`, etc.).
2. Start the stack:
    ```
    docker compose up -d
    ```
3. Open `http://localhost:8005` in your browser. The first account you create automatically becomes the admin.

The [Getting Started](https://github.com/sassanix/Warracker/wiki/Getting-Started) guide walks through each install route step by step, and [Configuration](https://github.com/sassanix/Warracker/wiki/Configuration) documents every `.env` variable.

### Other platforms

[![Unraid](https://img.shields.io/badge/Unraid-F15A24?style=for-the-badge&logo=unraid&logoColor=white)](https://ca.unraid.net/apps/warracker-0pkvcdo0mizgxc)
[![Proxmox](https://img.shields.io/badge/Proxmox-E57000?style=for-the-badge&logo=proxmox&logoColor=white)](https://github.com/sassanix/Warracker/tree/main/proxmox)
[![TrueNAS](https://img.shields.io/badge/TrueNAS-0095D5?style=for-the-badge&logo=truenas&logoColor=white)](https://github.com/sassanix/Warracker/tree/main/truenas)

One-click installs on Unraid (Community Apps), Proxmox VE (community helper script), and TrueNAS SCALE (Apps catalog) — see the [`proxmox/`](https://github.com/sassanix/Warracker/tree/main/proxmox) and [`truenas/`](https://github.com/sassanix/Warracker/tree/main/truenas) guides.

<details>
<summary>Full <code>docker-compose.yml</code> reference</summary>

```
services:
  warracker:
    image: ghcr.io/sassanix/warracker/main:latest
    ports:
      - "8005:80"
    volumes:
      - warracker_uploads:/data/uploads
    env_file:
      - .env
    depends_on:
      warrackerdb:
        condition: service_healthy
    restart: unless-stopped

  warrackerdb:
    image: postgres:15-alpine
    volumes:
      - postgres_data:/var/lib/postgresql/data
    env_file:
      - .env
    restart: unless-stopped
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB"]
      interval: 5s
      timeout: 5s
      retries: 5

volumes:
  postgres_data:
  warracker_uploads:
```

</details>

## 📝 Usage

The [User Guide](https://github.com/sassanix/Warracker/wiki/User-Guide) walks through every screen, button, and field; the essentials are below.

### Accounts & Roles

- The **first account created** in the system will automatically become the **Admin account**.  
- The Admin can manage other users, assign roles, and has full system permissions.  
- Regular users can only manage their own warranties unless granted additional privileges by the Admin.  

### Adding a Warranty

1. Click **Add New Warranty**. If you have the invoice, use **Scan invoice** at the top of the form: Warracker reads it with [OCR](https://github.com/sassanix/Warracker/wiki/User-Guide#scan-the-invoice-first-ocr), shows a review step, and pre-fills the product, vendor, purchase date, price, model, and serial. The scanned file is attached as the invoice document.
2. Check the pre-filled values, or fill in the product details manually.
3. Enter the warranty duration, and optionally upload a manual or other documentation.
4. Click the **Add Warranty** button.  

### Managing Warranties

- Use the search box to filter warranties.  
- Click the edit icon to modify warranty details.  
- Click the delete icon to remove a warranty.  
- A warranty that expires today is still counted as active (not expired) across the dashboard, warranty lists, and expiry notifications.  


To export or back up your warranties, open the **Data** menu and choose **Export** (CSV) or **Backup ZIP** (CSV, local documents, claims, and restore manifest). A single warranty can also be exported on its own as PDF, Excel, CSV, or ZIP from its card menu, next to **Show QR code** for a printable QR label; the **Scan QR** button in the header opens a warranty from its label. To import, click **Data** > **Import** and choose a `.csv` or Backup `.zip` file. If imported rows match warranties you already have, a [duplicate resolution step](https://github.com/sassanix/Warracker/wiki/User-Guide#duplicate-detection-on-import) lets you keep, overwrite, merge field by field, or keep both before anything is written. The full field reference, covering formats, which fields are required, and how exports encode values, is in the [User Guide](https://github.com/sassanix/Warracker/wiki/User-Guide#csv-import-and-export).

---


## 🌐 Localization Support

Warracker offers **full multilingual UI support** with **21 languages**, including **RTL (Right-to-Left) support**, instant language switching, and native name display. The language is auto-detected from your browser on first visit and saved to your profile. The full list of supported languages is in the [User Guide](https://github.com/sassanix/Warracker/wiki/User-Guide#languages).

---

## Why I Built This

Warracker was born from personal frustration with warranty confusion. When my father’s dishwasher broke, we had the invoice and assumed it was under warranty, only to find out we were referencing the wrong one, and the warranty had ended by a couple of months.

That experience, along with others like it, made me realize how common and avoidable these issues are. So I built **Warracker**, a simple, organized way to track purchases, receipts, and warranties. It has already saved me money by reminding me to get car repairs done before my warranty expired.

Inspired by [**Wallos**](https://github.com/ellite/Wallos), I wanted to bring the same clarity to warranties that it brought to subscriptions and share it with anyone who's ever been burned by missed coverage.


## Contributing

We welcome contributions and appreciate your interest in improving this project! The [Contributing](https://github.com/sassanix/Warracker/wiki/Contributing) page in the wiki covers the development environment setup and how translations work. To get started, please follow these steps:


### How to Contribute

1. **Fork** the repository.
2. **Create a branch** for your changes:
   `git checkout -b feature/amazing-feature`
3. **Commit** your changes:
   `git commit -m "Add: amazing feature"`
4. **Push** to your forked repository:
   `git push origin feature/amazing-feature`
5. **Open a Pull Request** with a clear explanation of your changes.

### 📌Contribution Guidelines

* **Start with an issue**: Before submitting a Pull Request, ensure the change has been discussed in an issue.
* **Help is welcome**: Check the [issues](../../issues) for open discussions or areas where help is needed.
* **Keep it focused**: Each Pull Request should focus on a single change or feature.
* **Follow project style**: Match the project's code style and naming conventions.
* **Be respectful**: We value inclusive and constructive collaboration.

### 🤝Contributors:  
<a href="https://github.com/sassanix/warracker/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=sassanix/warracker" />
</a>

### ❤️Supporters:

[<img src="https://avatars.githubusercontent.com/u/8194208?u=7ee82feed0044f85bcfc39f001643fe81a188f66&v=4&s=50" width="50"/>](https://github.com/SirSpidey)
[<img src="https://avatars.githubusercontent.com/u/6196195?v=4&s=50" width="50"/>](https://github.com/keithellis74)
[<img src="https://avatars.githubusercontent.com/u/79404036?v=4&s=50" width="50"/>](https://github.com/CristianKerr)
[<img src="https://avatars.githubusercontent.com/u/145632931?v=4&s=50" width="50"/>](https://github.com/rssmithtx)
[<img src="https://avatars.githubusercontent.com/u/110860055?v=4&s=50" width="50"/>](https://github.com/Morethanevil)
[<img src="https://avatars.githubusercontent.com/u/62118294?v=4&s=50" width="50"/>](https://github.com/Zephyr750)



<a href="https://buymeacoffee.com/sassanix"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" width="217" height="60"/></a>


## Join Our Community

[![Join our Discord server!](https://img.shields.io/badge/Join%20our%20Discord-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/PGxVS3U2Nw)

Want to discuss the project or need help? Join our Discord community!

## 🔒Security

Found a vulnerability? Please report it privately instead of opening a public issue — open a [private security advisory](https://github.com/sassanix/Warracker/security/advisories/new) or reach out on [Discord](https://discord.gg/PGxVS3U2Nw). We credit all responsible disclosures in the release notes and README acknowledgements. Hardening guidance — HTTPS, secrets, closing registration, backups — is on the [Security](https://github.com/sassanix/Warracker/wiki/Security) page in the wiki.

## 📜License

This project is licensed under the GNU Affero General Public License v3.0 - see the [LICENSE](LICENSE) file for details.

## 🙏Acknowledgements

*   [Flask](https://flask.palletsprojects.com)
*   [PostgreSQL](https://www.postgresql.org)
*   [Docker](https://www.docker.com)
*   [Chart.js](https://www.chartjs.org)
*   [Apprise](https://github.com/caronc/apprise)
*   [i18next](https://www.i18next.com)
*   [Font Awesome](https://fontawesome.com)

### Security researchers
*   [humidnhefty](https://github.com/humidnhefty) and the CSCE 413 (Texas A&M University) vulnerability-research team — Carrigan Royer, Jayani Singh, Seshadithya Saravanan, Aaditya Srinivasan, Miko Quinones — for the responsible disclosure of a stored XSS vulnerability.
*   [humidnhefty](https://github.com/humidnhefty) (Malik Abdullah, Lupine Security) — for the responsible disclosure of an authorization bypass on the `/api/files/` document-serving route.
*   [abyilmaz-BatuhanYILMAZ](https://github.com/abyilmaz-BatuhanYILMAZ) (Batuhan Yilmaz), for the responsible disclosure of an SSRF DNS rebinding issue in product photo URL fetching.
*   [gzhk9190](https://github.com/gzhk9190), for the responsible disclosure of seven security issues fixed in 1.1.0, covering Paperless document ownership, global-view write and claim access, OIDC email verification, JWT session revocation, rate limiting, and global-view settings handling.
*   Antoine Gaubil (Konvu), for the responsible disclosure of an invoice OCR and PDF photo oversized-image memory exhaustion issue fixed in 1.1.1 (`GHSA-cch8-fx37-qrr3`).


## ⭐Star History
<a href="https://star-history.com/#sassanix/Warracker&Date">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=sassanix/Warracker&type=Date&theme=dark" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=sassanix/Warracker&type=Date" />
   <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=sassanix/Warracker&type=Date" />
 </picture>
</a>
