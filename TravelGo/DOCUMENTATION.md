# TravelGo — Cloud-Based Travel Booking Platform Documentation

## 1. Project Overview

**TravelGo** is a full-stack, cloud-based travel booking platform built with **Python Flask**, **Boto3**, and **Amazon Web Services (AWS)**. Users can reserve **buses, trains, flights, and hotels** from a single responsive web interface.

### Key Features
- **User Authentication:** Register, log in, and log out with hashed passwords (`werkzeug.security`), `HttpOnly` session cookies, and CSRF token protection.
- **Unified Multi-Modal Search:** Search and sort buses, trains, flights, and hotels by route, city, keyword, travel date, price, or rating.
- **Interactive Bus Seat Selection:** Visual 8×4 bus cabin seat map (window & aisle seats) showing **Available**, **Selected**, and **Already Booked** seats synced per bus + date to prevent double-booking.
- **Hotel Luxury & Budget Filtering:** Dedicated quick-filter pills (**All Hotels**, **Luxury**, **Budget**) to compare five-star resorts against budget-friendly stays.
- **Booking Summaries & Printable E-Tickets:** Dedicated receipt page (`/booking/<booking_id>`) with itemized fare, booking ID, schedule, seats/guests, SNS status, and print layout.
- **Booking Cancellation & History:** Modal-confirmed cancellations update status to `CANCELLED`, immediately release bus seats, log an immutable audit entry in `TravelGo_History`, and send an **Amazon SNS** cancellation alert.
- **Zero-Key AWS Integration:** Uses an **AWS IAM Instance Role** on Amazon EC2 via Boto3's default credential chain — no hardcoded access keys or secrets.
- **Local Demo Mode Fallback:** If AWS credentials or DynamoDB tables are not set up yet (`STORAGE_MODE=auto`), the app automatically runs with an in-memory demo store so students can test every UI flow immediately on their laptop.

---

## 2. System Architecture

```mermaid
flowchart LR
    U["Traveler Browser (HTML / CSS / JS)"] -->|HTTP/HTTPS :5000 or :80| EC2["Amazon EC2 (Gunicorn + Flask app.py)"]
    EC2 -.->|Assumes Instance Profile| IAM["AWS IAM Role (TravelGo-EC2-Role)"]
    EC2 -->|Boto3 DynamoDB Resource| DDB[("Amazon DynamoDB")]
    EC2 -->|Boto3 SNS Client| SNS["Amazon SNS Topic"]
    SNS -->|Real-Time Email| EMAIL["User / Admin Email Alerts"]

    subgraph DDB_TABLES["DynamoDB Tables"]
        T1["TravelGo_Users (PK: email)"]
        T2["TravelGo_Bookings (PK: booking_id)"]
        T3["TravelGo_History (PK: history_id)"]
        T4["TravelGo_Listings (PK: item_id)"]
    end
    DDB --- DDB_TABLES
```

### Booking & Cancellation Sequence

```mermaid
sequenceDiagram
    actor User
    participant Flask as Flask (app.py on EC2)
    participant DDB as Amazon DynamoDB
    participant SNS as Amazon SNS

    User->>Flask: GET /bus/BUS-101/seats?date=YYYY-MM-DD
    Flask->>DDB: Scan TravelGo_Bookings (CONFIRMED seats)
    DDB-->>Flask: Occupied seat IDs (e.g. 1A, 2B)
    Flask-->>User: Render interactive seat map

    User->>Flask: POST /book/BUS-101 (selected seats + CSRF)
    Flask->>DDB: Verify no seat conflict + PutItem TravelGo_Bookings
    Flask->>DDB: PutItem TravelGo_History (action: BOOKED)
    Flask->>SNS: Publish BOOKING_CONFIRMED email
    Flask-->>User: Redirect to /booking/TG-BUS-XXXXXX

    User->>Flask: POST /booking/TG-BUS-XXXXXX/cancel
    Flask->>DDB: UpdateItem status=CANCELLED (releases seats)
    Flask->>DDB: PutItem TravelGo_History (action: CANCELLED)
    Flask->>SNS: Publish BOOKING_CANCELLED email
    Flask-->>User: Updated Cancelled Summary
```

---

## 3. Project Folder Structure

This project strictly follows the single-backend, single-templates-folder architecture with **no `static/` folder**:

```text
TravelGo/
├── app.py                 # Complete Python Flask backend + Boto3 AWS integration
├── requirements.txt       # Python dependencies (Flask, boto3, botocore, Werkzeug, gunicorn)
├── DOCUMENTATION.md       # Complete project, DynamoDB, SNS, IAM & EC2 guide
└── templates/             # All HTML files (with inline <style> CSS & <script> JS)
    ├── base.html          # Shared layout, design system, navbar, alerts, footer
    ├── index.html         # Hero landing page + multi-tab search widget
    ├── register.html      # Registration form + password strength meter
    ├── login.html         # Login form + local demo account helper
    ├── search.html        # Search results + hotel Luxury/Budget filter pills
    ├── seats.html         # Interactive bus seat picker (8x4 coach layout)
    ├── book.html          # Checkout page for trains, flights & hotels
    ├── summary.html       # Printable booking summary / e-ticket + cancel modal
    ├── dashboard.html     # User dashboard, booking tabs & history audit table
    └── error.html         # Friendly 404 / 500 error page
```

---

## 4. DynamoDB Database Design

TravelGo uses **4 purpose-built Amazon DynamoDB tables** with single-attribute partition keys so beginners can easily create and inspect them in the AWS Console.

### Table Summary

| Table Name | Partition Key | Type | Billing Mode | Purpose |
|---|---|---|---|---|
| `TravelGo_Users` | `email` | String (`S`) | On-Demand | Stores registered user accounts and password hashes |
| `TravelGo_Bookings` | `booking_id` | String (`S`) | On-Demand | Stores all bus, train, flight & hotel reservations and seat occupancy |
| `TravelGo_History` | `history_id` | String (`S`) | On-Demand | Immutable audit log of `BOOKED` and `CANCELLED` actions |
| `TravelGo_Listings` | `item_id` | String (`S`) | On-Demand | Catalog of buses, trains, flights, and luxury/budget hotels |

---

### 4.1 `TravelGo_Users`
- **Partition Key:** `email` (String) — lowercase user email address ensures natural uniqueness.
- **Sample Item:**
```json
{
  "email": "alex@example.com",
  "full_name": "Alex Morgan",
  "phone": "+1 555-0148",
  "password_hash": "scrypt:32768:8:1$...",
  "created_at": "2026-12-22 04:50:00 UTC"
}
```

### 4.2 `TravelGo_Bookings`
- **Partition Key:** `booking_id` (String) — e.g., `TG-BUS-A1B2C3`, `TG-TRN-D4E5F6`, `TG-FLT-98C7B6`, `TG-HTL-12AB34`.
- **Note:** Server calculates `total_price` from `TravelGo_Listings` (never trusts client-sent totals). When a bus booking is cancelled, its `status` changes to `"CANCELLED"`, which automatically frees those seats for future bookings.
- **Sample Item:**
```json
{
  "booking_id": "TG-BUS-A1B2C3",
  "user_email": "alex@example.com",
  "service_type": "bus",
  "item_id": "BUS-101",
  "item_name": "Apex Express Coach",
  "operator": "TravelGo Coachlines",
  "origin": "New York",
  "destination": "Boston",
  "city": "New York",
  "category": "ac-coach",
  "travel_date": "2026-12-23",
  "departure_time": "07:30",
  "arrival_time": "11:45",
  "seats": ["2A", "2B"],
  "passengers": 2,
  "nights": 0,
  "unit_price": 39,
  "total_price": 78,
  "status": "CONFIRMED",
  "passenger_name": "Alex Morgan",
  "passenger_phone": "+1 555-0148",
  "special_requests": "Window seat preferred",
  "sns_notified": true,
  "created_at": "2026-12-22 04:55:10 UTC",
  "cancelled_at": ""
}
```

### 4.3 `TravelGo_History`
- **Partition Key:** `history_id` (String) — e.g., `HIS-7F3E21A9`.
- **Sample Item:**
```json
{
  "history_id": "HIS-7F3E21A9",
  "user_email": "alex@example.com",
  "booking_id": "TG-BUS-A1B2C3",
  "action": "BOOKED",
  "service_type": "bus",
  "summary": "Booked Apex Express Coach (New York -> Boston) seats 2A, 2B",
  "amount": 78,
  "timestamp": "2026-12-22 04:55:10 UTC"
}
```

### 4.4 `TravelGo_Listings`
- **Partition Key:** `item_id` (String) — e.g., `BUS-101`, `TRN-201`, `FLT-301`, `HTL-401`.
- **Hotel Filtering:** Hotels use `"category": "luxury"` or `"category": "budget"`.
- **Sample Item:**
```json
{
  "item_id": "HTL-401",
  "service_type": "hotel",
  "name": "Grand Meridian Hotel",
  "operator": "Meridian Collection",
  "origin": "New York",
  "destination": "New York",
  "city": "New York",
  "category": "luxury",
  "price": 340,
  "duration": "Per night",
  "departure_time": "15:00",
  "arrival_time": "11:00",
  "rating": 4.9,
  "total_seats": 40,
  "amenities": ["Rooftop Pool", "Spa & Sauna", "Fine Dining", "Valet", "Free Wi-Fi"],
  "description": "Five-star architectural landmark in Midtown featuring skyline suites and butler service."
}
```

> **Production Scaling Tip:** In this beginner-friendly version, `app.py` queries user bookings and bus seat occupancy with `scan` + `FilterExpression`. For high-traffic production workloads, add Global Secondary Indexes (GSIs) on `user_email` (`TravelGo_Bookings`, `TravelGo_History`) and `item_id` + `travel_date` (`TravelGo_Bookings`).

---

### 4.5 Step-by-Step: Create DynamoDB Tables Manually in AWS Console

Repeat these steps **4 times** (once per table), keeping all tables in the **same AWS Region** (e.g., `us-east-1`):

1. Sign in to the **AWS Management Console**.
2. Search for **DynamoDB** in the top search bar and open the DynamoDB Console.
3. Verify your region in the top-right corner (for example, **US East (N. Virginia) `us-east-1`**).
4. Click **Tables** in the left navigation menu, then click the orange **Create table** button.
5. Enter the exact **Table name** and **Partition key** (type **String**):
   - Table 1: Name = `TravelGo_Users`, Partition key = `email` (`String`)
   - Table 2: Name = `TravelGo_Bookings`, Partition key = `booking_id` (`String`)
   - Table 3: Name = `TravelGo_History`, Partition key = `history_id` (`String`)
   - Table 4: Name = `TravelGo_Listings`, Partition key = `item_id` (`String`)
6. Leave **Sort key** blank.
7. Under **Table settings**, select **Customize settings**.
8. Under **Capacity mode**, choose **On-demand** (recommended for students — you only pay for actual reads/writes, covered nicely by Free Tier usage).
9. Leave encryption and deletion protection at their default settings.
10. Click **Create table** and wait ~15–30 seconds until the status shows **Active**.

### 4.6 Optional: Create Tables Using AWS CLI

```bash
REGION="us-east-1"

aws dynamodb create-table --region $REGION --table-name TravelGo_Users \
  --attribute-definitions AttributeName=email,AttributeType=S \
  --key-schema AttributeName=email,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name TravelGo_Bookings \
  --attribute-definitions AttributeName=booking_id,AttributeType=S \
  --key-schema AttributeName=booking_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name TravelGo_History \
  --attribute-definitions AttributeName=history_id,AttributeType=S \
  --key-schema AttributeName=history_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name TravelGo_Listings \
  --attribute-definitions AttributeName=item_id,AttributeType=S \
  --key-schema AttributeName=item_id,KeyType=HASH --billing-mode PAY_PER_REQUEST
```

### 4.7 Seeding `TravelGo_Listings`
`app.py` **automatically seeds** `TravelGo_Listings` on startup if the table is empty! You can also run it manually anytime:

```bash
python3 app.py --seed
```

### 4.8 How `app.py` Connects to DynamoDB via Boto3
- Uses `boto3.resource("dynamodb", region_name=AWS_REGION)` — inherits credentials automatically from the attached **EC2 IAM Role** (or local AWS profile).
- Includes recursive `to_dynamodb()` and `from_dynamodb()` helpers to convert Python `float` values to/from DynamoDB `Decimal` (preventing the common `Float types are not supported` error).
- Uses `ConditionExpression=Attr("email").not_exists()` on user creation to prevent overwriting existing accounts.

---

## 5. Amazon SNS Setup (Real-Time Email Notifications)

1. Open the **Amazon SNS** Console in the **same region** as your DynamoDB tables (e.g., `us-east-1`).
2. In the left menu, click **Topics** → **Create topic**.
3. Choose **Standard**.
4. Name: `TravelGo-Notifications`.
5. Click **Create topic**.
6. Copy the **Topic ARN** (looks like `arn:aws:sns:us-east-1:123456789012:TravelGo-Notifications`). Save this for `SNS_TOPIC_ARN`.
7. Inside the new topic, click **Create subscription**:
   - **Protocol:** `Email`
   - **Endpoint:** Your email address (e.g., `student@example.com`)
   - Click **Create subscription**.
8. Open your email inbox, find the message from **AWS Notifications**, and click **Confirm subscription**.
9. The subscription status in the AWS Console will change from *Pending confirmation* to **Confirmed**.

Now, every booking confirmation and cancellation triggers `sns_client.publish(...)` in `app.py` and delivers an instant email summary!

---

## 6. AWS IAM Role Setup (Least-Privilege Security)

Never put AWS access keys (`AKIA...`) inside `app.py` or on EC2. Attach an **IAM Role** instead.

### Step 1: Create the Custom IAM Policy
1. Open the **IAM** Console → **Policies** → **Create policy**.
2. Switch to the **JSON** tab and paste the following (replace `us-east-1` and `YOUR_ACCOUNT_ID` with your actual region and 12-digit AWS account ID):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "TravelGoDynamoDBAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:BatchWriteItem",
        "dynamodb:Scan",
        "dynamodb:Query"
      ],
      "Resource": [
        "arn:aws:dynamodb:us-east-1:YOUR_ACCOUNT_ID:table/TravelGo_Users",
        "arn:aws:dynamodb:us-east-1:YOUR_ACCOUNT_ID:table/TravelGo_Bookings",
        "arn:aws:dynamodb:us-east-1:YOUR_ACCOUNT_ID:table/TravelGo_History",
        "arn:aws:dynamodb:us-east-1:YOUR_ACCOUNT_ID:table/TravelGo_Listings"
      ]
    },
    {
      "Sid": "TravelGoSNSPublish",
      "Effect": "Allow",
      "Action": "sns:Publish",
      "Resource": "arn:aws:sns:us-east-1:YOUR_ACCOUNT_ID:TravelGo-Notifications"
    }
  ]
}
```

3. Click **Next**, name it `TravelGo-App-Policy`, and click **Create policy**.

### Step 2: Create the EC2 IAM Role
1. In **IAM**, click **Roles** → **Create role**.
2. **Trusted entity type:** `AWS service`.
3. **Use case:** Select **EC2**, then click **Next**.
4. Search for and check `TravelGo-App-Policy`, then click **Next**.
5. Name the role `TravelGo-EC2-Role` and click **Create role**.

---

## 7. Amazon EC2 Deployment Guide

### Step 1: Launch an EC2 Instance
1. Open **EC2** Console → **Launch instance**.
2. **Name:** `TravelGo-Server`.
3. **AMI:** Ubuntu Server 22.04/24.04 LTS (or Amazon Linux 2023).
4. **Instance type:** `t2.micro` or `t3.micro` (Free Tier eligible).
5. **Key pair:** Create or select a `.pem` key pair for SSH.
6. **Network / Security Group rules:**
   - **SSH** — TCP Port `22` — Source: *My IP*
   - **Custom TCP** — Port `5000` — Source: `0.0.0.0/0` (for direct Flask/Gunicorn testing)
   - *(Optional)* **HTTP** — Port `80` — Source: `0.0.0.0/0` (if using Nginx reverse proxy)
7. Under **Advanced details** → **IAM instance profile**, choose `TravelGo-EC2-Role`.
   *(Already launched? Go to EC2 → Select Instance → Actions → Security → Modify IAM role.)*
8. Click **Launch instance**.

### Step 2: Connect via SSH & Install Dependencies

```bash
chmod 400 your-key.pem
ssh -i your-key.pem ubuntu@YOUR_EC2_PUBLIC_IP

# Update packages & install Python venv
sudo apt update && sudo apt install -y python3 python3-pip python3-venv git
```

*(For Amazon Linux 2023, use `sudo dnf install -y python3 python3-pip git` and connect as `ec2-user`.)*

### Step 3: Upload Project & Create Virtual Environment

```bash
# Option A: Copy from your laptop using scp
# scp -i your-key.pem -r TravelGo ubuntu@YOUR_EC2_PUBLIC_IP:~/

cd ~/TravelGo
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Step 4: Configure Environment Variables & Seed Listings

```bash
export STORAGE_MODE="aws"
export AWS_REGION="us-east-1"
export SNS_TOPIC_ARN="arn:aws:sns:us-east-1:YOUR_ACCOUNT_ID:TravelGo-Notifications"
export FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

# Verify DynamoDB access & seed 26 travel listings (runs automatically on startup too)
python3 app.py --seed
```

### Step 5: Smoke-Test & Run Permanently with Gunicorn + systemd

Quick manual check:
```bash
gunicorn -w 2 -b 0.0.0.0:5000 app:app
```
Visit `http://YOUR_EC2_PUBLIC_IP:5000` and `http://YOUR_EC2_PUBLIC_IP:5000/health` (should show `"storage_mode": "dynamodb"` and `"sns_configured": true`).

To keep TravelGo running in the background across reboots, create `/etc/systemd/system/travelgo.service`:

```ini
[Unit]
Description=TravelGo Flask Travel Booking Platform
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/TravelGo
Environment="STORAGE_MODE=aws"
Environment="AWS_REGION=us-east-1"
Environment="SNS_TOPIC_ARN=arn:aws:sns:us-east-1:YOUR_ACCOUNT_ID:TravelGo-Notifications"
Environment="FLASK_SECRET_KEY=REPLACE_WITH_A_RANDOM_64_CHAR_HEX_STRING"
ExecStart=/home/ubuntu/TravelGo/venv/bin/gunicorn -w 2 -b 0.0.0.0:5000 app:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

Enable and start the service:
```bash
sudo systemctl daemon-reload
sudo systemctl enable travelgo
sudo systemctl start travelgo
sudo systemctl status travelgo
```

View live logs anytime:
```bash
sudo journalctl -u travelgo -f
```

---

## 8. Running Locally (Without AWS)

Students can run the entire app on their laptop before deploying to EC2:

```bash
cd TravelGo
python -m venv venv
# Windows PowerShell: .\venv\Scripts\Activate.ps1
# macOS / Linux:      source venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:5000**.
- Navbar pill displays **Local Demo** when AWS is not configured, and automatically switches to **AWS Live** on EC2.
- Local Demo Mode includes a ready-to-use account:
  - **Email:** `demo@travelgo.com`
  - **Password:** `Travel@123`
- Pre-booked seats `1A`, `2B`, `3C`, `4D` are already placed on `BUS-101` (New York → Boston) for tomorrow so you can immediately verify occupied vs. available seat styling.

### Environment Variables Reference

| Variable | Default | Description |
|---|---|---|
| `STORAGE_MODE` | `auto` | `auto` (use AWS if reachable, else local demo), `aws` (strict AWS), or `local` (forced demo) |
| `AWS_REGION` | `us-east-1` | Region hosting DynamoDB tables and SNS topic |
| `USERS_TABLE` | `TravelGo_Users` | DynamoDB users table name |
| `BOOKINGS_TABLE` | `TravelGo_Bookings` | DynamoDB bookings table name |
| `HISTORY_TABLE` | `TravelGo_History` | DynamoDB activity history table name |
| `LISTINGS_TABLE` | `TravelGo_Listings` | DynamoDB listings catalog table name |
| `SNS_TOPIC_ARN` | *(empty)* | Amazon SNS Topic ARN for booking/cancellation alerts |
| `FLASK_SECRET_KEY` | *(random)* | Secret key for Flask session cookies (set explicitly in production!) |
| `COOKIE_SECURE` | `false` | Set `true` when serving behind HTTPS |
| `PORT` / `HOST` | `5000` / `0.0.0.0` | Server bind address and port |

---

## 9. End-to-End Testing Checklist

| # | Test Case | Steps | Expected Result |
|---|---|---|---|
| 1 | **Health Check** | Visit `/health` | Returns JSON `status: "ok"` and storage mode |
| 2 | **User Registration** | Register a new user at `/register` | User saved in `TravelGo_Users` with hashed password; redirected to `/dashboard` |
| 3 | **Login / Logout** | Log out and sign back in at `/login` | Session works; invalid password shows error banner |
| 4 | **Bus Search & Seat Picker** | Search Buses (`New York` → `Boston`) → click **Select Seats** on `BUS-101` | Interactive 8×4 cabin loads; booked seats disabled; selecting seats updates live fare |
| 5 | **Double-Booking Guard** | Book seats `5A, 5B` on `BUS-101`, then open `/bus/BUS-101/seats` again | Seats `5A` and `5B` now appear greyed out/booked |
| 6 | **Hotel Luxury / Budget Filter** | Go to Hotels → click **Luxury** then **Budget** | Only luxury (4–5★) or budget stays appear respectively |
| 7 | **Train & Flight Booking** | Reserve a train or flight with 2 passengers | Total price computed server-side (`unit_price × 2`), summary receipt rendered |
| 8 | **SNS Confirmation Alert** | Check email inbox after booking (in AWS mode) | Real-time `TravelGo Booking Confirmed` email received |
| 9 | **Booking Cancellation** | Click **Cancel Booking** → confirm modal | Status changes to `CANCELLED`, `TravelGo_History` records `CANCELLED`, bus seats are released, SNS cancellation email sent |
| 10 | **Print Summary** | Open `/booking/<id>` → click **Print Summary** | Clean receipt layout with navbar/buttons hidden |

---

## 10. Troubleshooting & Cleanup

- **`NoCredentialsError` on EC2:** Confirm `TravelGo-EC2-Role` is attached via *Actions → Security → Modify IAM role*.
- **`ResourceNotFoundException`:** Verify all 4 table names match **exactly** (case-sensitive) and are created in the same region as `AWS_REGION`.
- **SNS emails not arriving:** Check your inbox **Spam/Junk** folder, confirm the subscription link was clicked, and verify `SNS_TOPIC_ARN` matches the topic region.
- **Cannot reach port 5000 in browser:** Add an inbound **Custom TCP 5000** rule to the EC2 Security Group and ensure you access `http://` (not `https://`).
- **Avoid Unexpected AWS Charges (Cleanup):** After completing the lab, terminate the EC2 instance, delete the 4 DynamoDB tables, and delete the SNS topic & IAM role if no longer needed.
