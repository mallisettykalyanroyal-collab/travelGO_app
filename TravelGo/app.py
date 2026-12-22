"""
TravelGo - Cloud-Based Full-Stack Travel Booking Platform
=========================================================
Backend:  Python Flask + Boto3 (Amazon DynamoDB, Amazon SNS, AWS IAM Role, EC2-ready)
Frontend: Single templates/ folder with embedded CSS & JavaScript (no static/ folder)

Usage:
    # Local run (auto-detects AWS; falls back to in-memory demo mode if AWS is not configured)
    python app.py

    # Enforce real AWS DynamoDB + SNS mode (recommended on Amazon EC2)
    STORAGE_MODE=aws AWS_REGION=us-east-1 SNS_TOPIC_ARN=arn:aws:sns:... python app.py

    # Seed the TravelGo_Listings DynamoDB table manually
    python app.py --seed

    # Production run on Amazon EC2 with Gunicorn
    gunicorn -w 2 -b 0.0.0.0:5000 app:app
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import sys
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Configuration & Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("travelgo")

AWS_REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
STORAGE_MODE = os.environ.get("STORAGE_MODE", "auto").strip().lower()  # auto | aws | local

USERS_TABLE_NAME = os.environ.get("USERS_TABLE", "TravelGo_Users")
BOOKINGS_TABLE_NAME = os.environ.get("BOOKINGS_TABLE", "TravelGo_Bookings")
HISTORY_TABLE_NAME = os.environ.get("HISTORY_TABLE", "TravelGo_History")
LISTINGS_TABLE_NAME = os.environ.get("LISTINGS_TABLE", "TravelGo_Listings")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", secrets.token_hex(32))
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("COOKIE_SECURE", "false").lower() == "true"

# Standard bus seat layout: 8 rows x 4 seats (A, B | aisle | C, D) = 32 seats
BUS_ROWS = 8
BUS_COLS = ["A", "B", "C", "D"]
MAX_SEATS_PER_BOOKING = 6
SERVICE_TYPES = {
    "bus": {"label": "Buses", "singular": "Bus", "unit": "seat"},
    "train": {"label": "Trains", "singular": "Train", "unit": "passenger"},
    "flight": {"label": "Flights", "singular": "Flight", "unit": "passenger"},
    "hotel": {"label": "Hotels", "singular": "Hotel", "unit": "night"},
}

# ---------------------------------------------------------------------------
# Seed Catalog (Buses, Trains, Flights & Hotels)
# ---------------------------------------------------------------------------

DEFAULT_LISTINGS: list[dict[str, Any]] = [
    # --- BUSES ---
    {
        "item_id": "BUS-101",
        "service_type": "bus",
        "name": "Apex Express Coach",
        "operator": "TravelGo Coachlines",
        "origin": "New York",
        "destination": "Boston",
        "city": "New York",
        "category": "ac-coach",
        "price": 39,
        "duration": "4h 15m",
        "departure_time": "07:30",
        "arrival_time": "11:45",
        "rating": 4.7,
        "total_seats": 32,
        "amenities": ["Wi-Fi", "Power Outlets", "Reclining Seats", "AC", "Live Tracking"],
        "description": "Direct luxury highway coach with spacious legroom and panoramic windows.",
    },
    {
        "item_id": "BUS-102",
        "service_type": "bus",
        "name": "NightOwl Sleeper Cruiser",
        "operator": "Liberty Bus Co.",
        "origin": "New York",
        "destination": "Boston",
        "city": "New York",
        "category": "sleeper",
        "price": 29,
        "duration": "4h 30m",
        "departure_time": "22:00",
        "arrival_time": "02:30",
        "rating": 4.4,
        "total_seats": 32,
        "amenities": ["USB Charging", "Reading Light", "AC", "Blanket"],
        "description": "Comfortable evening departure ideal for budget-savvy commuters.",
    },
    {
        "item_id": "BUS-103",
        "service_type": "bus",
        "name": "Capital Corridor Volvo",
        "operator": "MetroCoach",
        "origin": "New York",
        "destination": "Washington DC",
        "city": "New York",
        "category": "ac-coach",
        "price": 35,
        "duration": "4h 20m",
        "departure_time": "08:00",
        "arrival_time": "12:20",
        "rating": 4.6,
        "total_seats": 32,
        "amenities": ["Wi-Fi", "Restroom", "AC", "Extra Legroom"],
        "description": "Frequent express service connecting Midtown Manhattan to Union Station.",
    },
    {
        "item_id": "BUS-104",
        "service_type": "bus",
        "name": "Pacific Coast Liner",
        "operator": "WestWave Transit",
        "origin": "Los Angeles",
        "destination": "San Francisco",
        "city": "Los Angeles",
        "category": "luxury-coach",
        "price": 54,
        "duration": "6h 45m",
        "departure_time": "09:15",
        "arrival_time": "16:00",
        "rating": 4.8,
        "total_seats": 32,
        "amenities": ["Wi-Fi", "Snacks", "Reclining Seats", "Power Outlets", "Restroom"],
        "description": "Scenic daytime ride along California with complimentary refreshments.",
    },
    {
        "item_id": "BUS-105",
        "service_type": "bus",
        "name": "Great Lakes Shuttle",
        "operator": "Midwest Express",
        "origin": "Chicago",
        "destination": "Detroit",
        "city": "Chicago",
        "category": "ac-coach",
        "price": 32,
        "duration": "4h 50m",
        "departure_time": "10:00",
        "arrival_time": "14:50",
        "rating": 4.3,
        "total_seats": 32,
        "amenities": ["Wi-Fi", "AC", "USB Charging", "Luggage Storage"],
        "description": "Reliable intercity coach with downtown pickup and drop-off points.",
    },
    {
        "item_id": "BUS-106",
        "service_type": "bus",
        "name": "Sunshine State Express",
        "operator": "Florida Glide",
        "origin": "Miami",
        "destination": "Orlando",
        "city": "Miami",
        "category": "ac-coach",
        "price": 28,
        "duration": "3h 55m",
        "departure_time": "06:45",
        "arrival_time": "10:40",
        "rating": 4.5,
        "total_seats": 32,
        "amenities": ["Wi-Fi", "AC", "Power Outlets", "Bottled Water"],
        "description": "Fast morning connection between South Beach and Orlando theme parks.",
    },
    # --- TRAINS ---
    {
        "item_id": "TRN-201",
        "service_type": "train",
        "name": "Northeast Regional 174",
        "operator": "RailLink America",
        "origin": "New York",
        "destination": "Boston",
        "city": "New York",
        "category": "high-speed",
        "price": 78,
        "duration": "3h 40m",
        "departure_time": "08:15",
        "arrival_time": "11:55",
        "rating": 4.8,
        "total_seats": 120,
        "amenities": ["Quiet Car", "Cafe Car", "Wi-Fi", "Power Outlets", "Wide Seats"],
        "description": "Smooth city-center to city-center express train with zero traffic delays.",
    },
    {
        "item_id": "TRN-202",
        "service_type": "train",
        "name": "Acela First Express",
        "operator": "RailLink America",
        "origin": "New York",
        "destination": "Washington DC",
        "city": "New York",
        "category": "high-speed",
        "price": 115,
        "duration": "2h 50m",
        "departure_time": "09:00",
        "arrival_time": "11:50",
        "rating": 4.9,
        "total_seats": 90,
        "amenities": ["Priority Boarding", "Wi-Fi", "Bistro Service", "Conference Tables"],
        "description": "High-speed rail designed for rapid business and leisure travel.",
    },
    {
        "item_id": "TRN-203",
        "service_type": "train",
        "name": "Heartland Flyer 303",
        "operator": "Prairie Rail",
        "origin": "Chicago",
        "destination": "St. Louis",
        "city": "Chicago",
        "category": "express",
        "price": 46,
        "duration": "5h 10m",
        "departure_time": "07:00",
        "arrival_time": "12:10",
        "rating": 4.4,
        "total_seats": 110,
        "amenities": ["Wi-Fi", "Dining Lounge", "Luggage Racks", "AC"],
        "description": "Comfortable Midwest rail corridor with panoramic countryside views.",
    },
    {
        "item_id": "TRN-204",
        "service_type": "train",
        "name": "Pacific Surfliner 774",
        "operator": "CoastRail",
        "origin": "Los Angeles",
        "destination": "San Diego",
        "city": "Los Angeles",
        "category": "scenic",
        "price": 42,
        "duration": "2h 55m",
        "departure_time": "10:10",
        "arrival_time": "13:05",
        "rating": 4.8,
        "total_seats": 100,
        "amenities": ["Ocean Views", "Wi-Fi", "Snack Bar", "Bike Racks"],
        "description": "Iconic coastal journey hugging the Pacific shoreline.",
    },
    {
        "item_id": "TRN-205",
        "service_type": "train",
        "name": "Sierra Gold Line",
        "operator": "BayTransit Rail",
        "origin": "San Francisco",
        "destination": "Sacramento",
        "city": "San Francisco",
        "category": "commuter",
        "price": 34,
        "duration": "2h 05m",
        "departure_time": "11:30",
        "arrival_time": "13:35",
        "rating": 4.5,
        "total_seats": 140,
        "amenities": ["Wi-Fi", "Power Outlets", "Accessible Seating", "Cafe"],
        "description": "Frequent and reliable regional rail linking the Bay Area to the capital.",
    },
    {
        "item_id": "TRN-206",
        "service_type": "train",
        "name": "BrightCoast Express",
        "operator": "SunRail",
        "origin": "Miami",
        "destination": "Orlando",
        "city": "Miami",
        "category": "high-speed",
        "price": 69,
        "duration": "3h 15m",
        "departure_time": "13:00",
        "arrival_time": "16:15",
        "rating": 4.7,
        "total_seats": 96,
        "amenities": ["Lounge Access", "Wi-Fi", "Leather Seats", "Complimentary Drink"],
        "description": "Modern electric-feel rail service with sleek stations and fast Wi-Fi.",
    },
    # --- FLIGHTS ---
    {
        "item_id": "FLT-301",
        "service_type": "flight",
        "name": "TG-401 Nonstop",
        "operator": "SkyBridge Air",
        "origin": "New York",
        "destination": "Los Angeles",
        "city": "New York",
        "category": "nonstop",
        "price": 249,
        "duration": "6h 10m",
        "departure_time": "08:30",
        "arrival_time": "11:40",
        "rating": 4.7,
        "total_seats": 180,
        "amenities": ["Cabin Bag Included", "In-flight Wi-Fi", "Seatback Screen", "Meal"],
        "description": "Coast-to-coast nonstop Boeing 787 flight from JFK to LAX.",
    },
    {
        "item_id": "FLT-302",
        "service_type": "flight",
        "name": "TG-212 SunshineHop",
        "operator": "Azure Wings",
        "origin": "New York",
        "destination": "Miami",
        "city": "New York",
        "category": "nonstop",
        "price": 168,
        "duration": "3h 05m",
        "departure_time": "10:15",
        "arrival_time": "13:20",
        "rating": 4.6,
        "total_seats": 160,
        "amenities": ["Personal Item", "USB Power", "Snacks", "Beverages"],
        "description": "Quick morning hop directly into sunny Miami International.",
    },
    {
        "item_id": "FLT-303",
        "service_type": "flight",
        "name": "TG-518 BayDirect",
        "operator": "AeroNova",
        "origin": "Chicago",
        "destination": "San Francisco",
        "city": "Chicago",
        "category": "nonstop",
        "price": 195,
        "duration": "4h 35m",
        "departure_time": "12:00",
        "arrival_time": "14:35",
        "rating": 4.5,
        "total_seats": 172,
        "amenities": ["Carry-on Included", "In-flight Entertainment", "Wi-Fi", "Snacks"],
        "description": "Smooth transcontinental flight departing Chicago O'Hare.",
    },
    {
        "item_id": "FLT-304",
        "service_type": "flight",
        "name": "TG-109 HarborJet",
        "operator": "SkyBridge Air",
        "origin": "Boston",
        "destination": "Chicago",
        "city": "Boston",
        "category": "nonstop",
        "price": 139,
        "duration": "2h 40m",
        "departure_time": "06:50",
        "arrival_time": "08:30",
        "rating": 4.4,
        "total_seats": 150,
        "amenities": ["Fast Boarding", "Wi-Fi", "Coffee Service", "USB Power"],
        "description": "Early-bird business route ideal for same-day arrivals.",
    },
    {
        "item_id": "FLT-305",
        "service_type": "flight",
        "name": "TG-630 Cascade Air",
        "operator": "NorthStar Airlines",
        "origin": "Seattle",
        "destination": "Los Angeles",
        "city": "Seattle",
        "category": "nonstop",
        "price": 124,
        "duration": "2h 35m",
        "departure_time": "14:20",
        "arrival_time": "16:55",
        "rating": 4.8,
        "total_seats": 162,
        "amenities": ["Extra Legroom Option", "Local Snacks", "Wi-Fi", "Power Outlets"],
        "description": "Award-winning West Coast shuttle with punctual departure records.",
    },
    {
        "item_id": "FLT-306",
        "service_type": "flight",
        "name": "TG-785 FamilyJet",
        "operator": "Azure Wings",
        "origin": "Washington DC",
        "destination": "Orlando",
        "city": "Washington DC",
        "category": "nonstop",
        "price": 119,
        "duration": "2h 20m",
        "departure_time": "09:45",
        "arrival_time": "12:05",
        "rating": 4.5,
        "total_seats": 168,
        "amenities": ["Family Boarding", "Entertainment App", "Snacks", "AC"],
        "description": "Hassle-free nonstop flight tailored for weekend getaways and families.",
    },
    # --- HOTELS: LUXURY ---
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
        "description": "Five-star architectural landmark in Midtown featuring skyline suites and butler service.",
    },
    {
        "item_id": "HTL-402",
        "service_type": "hotel",
        "name": "The Azure Bay Resort",
        "operator": "Azure Hospitality",
        "origin": "Miami",
        "destination": "Miami",
        "city": "Miami",
        "category": "luxury",
        "price": 395,
        "duration": "Per night",
        "departure_time": "15:00",
        "arrival_time": "11:00",
        "rating": 4.9,
        "total_seats": 35,
        "amenities": ["Private Beach", "Infinity Pool", "Oceanfront Spa", "Concierge", "Breakfast"],
        "description": "Oceanfront sanctuary offering private cabanas, turquoise views, and gourmet dining.",
    },
    {
        "item_id": "HTL-403",
        "service_type": "hotel",
        "name": "Skyline Imperial Suites",
        "operator": "Imperial Hotels",
        "origin": "Los Angeles",
        "destination": "Los Angeles",
        "city": "Los Angeles",
        "category": "luxury",
        "price": 310,
        "duration": "Per night",
        "departure_time": "15:00",
        "arrival_time": "12:00",
        "rating": 4.8,
        "total_seats": 50,
        "amenities": ["Heated Pool", "Sky Bar", "Fitness Club", "Room Service", "Airport Shuttle"],
        "description": "Ultra-modern Beverly-adjacent luxury suites designed for effortless relaxation.",
    },
    {
        "item_id": "HTL-404",
        "service_type": "hotel",
        "name": "Beacon Hill Heritage",
        "operator": "Crown Heritage",
        "origin": "Boston",
        "destination": "Boston",
        "city": "Boston",
        "category": "luxury",
        "price": 285,
        "duration": "Per night",
        "departure_time": "15:00",
        "arrival_time": "11:00",
        "rating": 4.8,
        "total_seats": 28,
        "amenities": ["Historic Lounge", "Chef Restaurant", "Spa", "Free Wi-Fi", "Valet"],
        "description": "Boutique luxury estate blending timeless New England charm with modern comfort.",
    },
    # --- HOTELS: BUDGET ---
    {
        "item_id": "HTL-501",
        "service_type": "hotel",
        "name": "Harborview Inn",
        "operator": "Harbor Stays",
        "origin": "New York",
        "destination": "New York",
        "city": "New York",
        "category": "budget",
        "price": 92,
        "duration": "Per night",
        "departure_time": "14:00",
        "arrival_time": "11:00",
        "rating": 4.2,
        "total_seats": 60,
        "amenities": ["Free Wi-Fi", "24/7 Front Desk", "Breakfast Grab-and-Go", "Subway Access"],
        "description": "Clean, cozy, smartly located rooms steps from transit with zero surprise fees.",
    },
    {
        "item_id": "HTL-502",
        "service_type": "hotel",
        "name": "SunnyStay Express",
        "operator": "SunnyStay Group",
        "origin": "Miami",
        "destination": "Miami",
        "city": "Miami",
        "category": "budget",
        "price": 78,
        "duration": "Per night",
        "departure_time": "14:00",
        "arrival_time": "11:00",
        "rating": 4.1,
        "total_seats": 75,
        "amenities": ["Free Wi-Fi", "Pool Access", "AC", "Free Parking"],
        "description": "Bright, affordable stay near Miami's vibrant dining and beach districts.",
    },
    {
        "item_id": "HTL-503",
        "service_type": "hotel",
        "name": "Pacific Pocket Lodge",
        "operator": "PocketStays",
        "origin": "Los Angeles",
        "destination": "Los Angeles",
        "city": "Los Angeles",
        "category": "budget",
        "price": 86,
        "duration": "Per night",
        "departure_time": "14:00",
        "arrival_time": "11:00",
        "rating": 4.3,
        "total_seats": 55,
        "amenities": ["Free Wi-Fi", "Self Check-in", "Coffee Bar", "Laundry"],
        "description": "Minimalist boutique budget hotel built for solo explorers and students.",
    },
    {
        "item_id": "HTL-504",
        "service_type": "hotel",
        "name": "MetroNest Rooms",
        "operator": "MetroNest",
        "origin": "Chicago",
        "destination": "Chicago",
        "city": "Chicago",
        "category": "budget",
        "price": 74,
        "duration": "Per night",
        "departure_time": "14:00",
        "arrival_time": "11:00",
        "rating": 4.2,
        "total_seats": 80,
        "amenities": ["Free Wi-Fi", "Transit Adjacent", "Work Desk", "Luggage Storage"],
        "description": "Dependable downtown rooms offering unbeatable value right in Chicago Loop.",
    },
]

# ---------------------------------------------------------------------------
# DynamoDB Serialization Helpers
# ---------------------------------------------------------------------------

def to_dynamodb(obj: Any) -> Any:
    """Recursively convert Python floats to Decimal for DynamoDB compatibility."""
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: to_dynamodb(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dynamodb(v) for v in obj]
    return obj


def from_dynamodb(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimal values back to int/float."""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, dict):
        return {k: from_dynamodb(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_dynamodb(v) for v in obj]
    return obj


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def default_travel_date() -> str:
    return (date.today() + timedelta(days=1)).isoformat()


def generate_bus_seat_map() -> list[dict[str, Any]]:
    """Build the 8x4 seat layout metadata for bus seat picking."""
    rows = []
    for r in range(1, BUS_ROWS + 1):
        row_seats = []
        for c in BUS_COLS:
            seat_id = f"{r}{c}"
            position = "window" if c in ("A", "D") else "aisle"
            row_seats.append({"id": seat_id, "row": r, "col": c, "position": position})
        rows.append({"row": r, "left": row_seats[:2], "right": row_seats[2:]})
    return rows


# ---------------------------------------------------------------------------
# Storage & AWS Integration Layer (DynamoDB + SNS + IAM Role)
# ---------------------------------------------------------------------------

class TravelGoStorage:
    """
    Unified data layer that uses Amazon DynamoDB & Amazon SNS via Boto3
    when running with AWS credentials / EC2 IAM Role.

    If STORAGE_MODE='auto' and AWS is unreachable or tables are not created yet,
    it gracefully switches to an in-memory store so students can test the full
    booking flow immediately on their laptop before deploying to AWS.
    """

    def __init__(self) -> None:
        self.aws_active = False
        self.sns_active = False
        self.mode_reason = ""
        self.lock = threading.Lock()

        # Boto3 handles (used when aws_active is True)
        self.dynamodb = None
        self.sns_client = None
        self.users_table = None
        self.bookings_table = None
        self.history_table = None
        self.listings_table = None

        # In-memory fallback stores (used when aws_active is False)
        self._mem_users: dict[str, dict[str, Any]] = {}
        self._mem_bookings: dict[str, dict[str, Any]] = {}
        self._mem_history: dict[str, dict[str, Any]] = {}
        self._mem_listings: dict[str, dict[str, Any]] = {}

        self._initialize()

    def _initialize(self) -> None:
        if STORAGE_MODE == "local":
            self.mode_reason = "Local demo mode (STORAGE_MODE=local)"
            self._init_local_demo_data()
            logger.info("Running in LOCAL DEMO MODE.")
            return

        try:
            # Uses default Boto3 credential chain (EC2 IAM Role in production!)
            dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
            client = boto3.client("dynamodb", region_name=AWS_REGION)

            required_tables = [
                USERS_TABLE_NAME,
                BOOKINGS_TABLE_NAME,
                HISTORY_TABLE_NAME,
                LISTINGS_TABLE_NAME,
            ]
            # Verify connectivity and table existence
            for table_name in required_tables:
                client.describe_table(TableName=table_name)

            self.dynamodb = dynamodb
            self.users_table = dynamodb.Table(USERS_TABLE_NAME)
            self.bookings_table = dynamodb.Table(BOOKINGS_TABLE_NAME)
            self.history_table = dynamodb.Table(HISTORY_TABLE_NAME)
            self.listings_table = dynamodb.Table(LISTINGS_TABLE_NAME)
            self.aws_active = True
            self.mode_reason = f"Connected to Amazon DynamoDB ({AWS_REGION})"
            logger.info("Connected to AWS DynamoDB tables in %s.", AWS_REGION)

            # Seed listings table if empty
            existing = self.listings_table.scan(Limit=1).get("Items", [])
            if not existing:
                self.seed_dynamodb_listings()

            # Configure Amazon SNS client if Topic ARN is provided
            if SNS_TOPIC_ARN:
                self.sns_client = boto3.client("sns", region_name=AWS_REGION)
                self.sns_active = True
                logger.info("Amazon SNS enabled with topic: %s", SNS_TOPIC_ARN)
            else:
                logger.info("SNS_TOPIC_ARN not set; notifications will be logged only.")

        except (NoCredentialsError, ClientError, BotoCoreError) as exc:
            if STORAGE_MODE == "aws":
                logger.error("STORAGE_MODE=aws requested, but AWS initialization failed: %s", exc)
                raise
            self.aws_active = False
            self.sns_active = False
            self.mode_reason = f"Local demo fallback (AWS unavailable: {exc.__class__.__name__})"
            self._init_local_demo_data()
            logger.warning(
                "AWS DynamoDB not ready (%s). Falling back to LOCAL DEMO MODE. "
                "Create the DynamoDB tables and attach an IAM role on EC2 to enable live AWS mode.",
                exc,
            )

    def _init_local_demo_data(self) -> None:
        """Populate in-memory store with catalog, a demo user, and sample bookings."""
        for item in DEFAULT_LISTINGS:
            self._mem_listings[item["item_id"]] = dict(item)

        demo_email = "demo@travelgo.com"
        self._mem_users[demo_email] = {
            "email": demo_email,
            "full_name": "Alex Morgan",
            "phone": "+1 555-0148",
            "password_hash": generate_password_hash("Travel@123"),
            "created_at": utc_now_iso(),
        }

        tomorrow = default_travel_date()
        # Sample confirmed bus booking so users immediately see occupied seats on BUS-101
        sample_bus_booking_id = "TG-BUS-1001"
        self._mem_bookings[sample_bus_booking_id] = {
            "booking_id": sample_bus_booking_id,
            "user_email": "guest@example.com",
            "service_type": "bus",
            "item_id": "BUS-101",
            "item_name": "Apex Express Coach",
            "operator": "TravelGo Coachlines",
            "origin": "New York",
            "destination": "Boston",
            "city": "New York",
            "category": "ac-coach",
            "travel_date": tomorrow,
            "departure_time": "07:30",
            "arrival_time": "11:45",
            "seats": ["1A", "2B", "3C", "4D"],
            "passengers": 4,
            "nights": 0,
            "unit_price": 39,
            "total_price": 156,
            "status": "CONFIRMED",
            "passenger_name": "Jordan Lee",
            "passenger_phone": "+1 555-0102",
            "special_requests": "Window seats preferred",
            "sns_notified": False,
            "created_at": utc_now_iso(),
            "cancelled_at": "",
        }

        # Sample confirmed hotel booking for demo account
        sample_hotel_id = "TG-HTL-1002"
        self._mem_bookings[sample_hotel_id] = {
            "booking_id": sample_hotel_id,
            "user_email": demo_email,
            "service_type": "hotel",
            "item_id": "HTL-401",
            "item_name": "Grand Meridian Hotel",
            "operator": "Meridian Collection",
            "origin": "New York",
            "destination": "New York",
            "city": "New York",
            "category": "luxury",
            "travel_date": tomorrow,
            "departure_time": "15:00",
            "arrival_time": "11:00",
            "seats": [],
            "passengers": 2,
            "nights": 2,
            "unit_price": 340,
            "total_price": 680,
            "status": "CONFIRMED",
            "passenger_name": "Alex Morgan",
            "passenger_phone": "+1 555-0148",
            "special_requests": "High floor quiet room",
            "sns_notified": False,
            "created_at": utc_now_iso(),
            "cancelled_at": "",
        }
        self._mem_history["HIS-1001"] = {
            "history_id": "HIS-1001",
            "user_email": demo_email,
            "booking_id": sample_hotel_id,
            "action": "BOOKED",
            "service_type": "hotel",
            "summary": "Booked Grand Meridian Hotel (New York) for 2 nights",
            "amount": 680,
            "timestamp": utc_now_iso(),
        }

    def seed_dynamodb_listings(self) -> int:
        """Batch-write DEFAULT_LISTINGS into the DynamoDB TravelGo_Listings table."""
        if not self.aws_active:
            dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
            table = dynamodb.Table(LISTINGS_TABLE_NAME)
        else:
            table = self.listings_table

        with table.batch_writer() as batch:
            for item in DEFAULT_LISTINGS:
                batch.put_item(Item=to_dynamodb(item))
        logger.info("Seeded %d listings into %s.", len(DEFAULT_LISTINGS), LISTINGS_TABLE_NAME)
        return len(DEFAULT_LISTINGS)

    # --- USERS (TravelGo_Users, PK: email) ---

    def get_user(self, email: str) -> dict[str, Any] | None:
        email = email.strip().lower()
        if self.aws_active:
            resp = self.users_table.get_item(Key={"email": email})
            item = resp.get("Item")
            return from_dynamodb(item) if item else None
        return self._mem_users.get(email)

    def create_user(self, user: dict[str, Any]) -> None:
        email = user["email"].strip().lower()
        user["email"] = email
        if self.aws_active:
            self.users_table.put_item(
                Item=to_dynamodb(user),
                ConditionExpression=Attr("email").not_exists(),
            )
        else:
            with self.lock:
                if email in self._mem_users:
                    raise ValueError("Account with this email already exists.")
                self._mem_users[email] = dict(user)

    # --- LISTINGS (TravelGo_Listings, PK: item_id) ---

    def get_all_listings(self) -> list[dict[str, Any]]:
        if self.aws_active:
            items: list[dict[str, Any]] = []
            resp = self.listings_table.scan()
            items.extend(from_dynamodb(resp.get("Items", [])))
            while "LastEvaluatedKey" in resp:
                resp = self.listings_table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
                items.extend(from_dynamodb(resp.get("Items", [])))
            return items or [dict(i) for i in DEFAULT_LISTINGS]
        return [dict(i) for i in self._mem_listings.values()]

    def get_listing(self, item_id: str) -> dict[str, Any] | None:
        if self.aws_active:
            resp = self.listings_table.get_item(Key={"item_id": item_id})
            item = resp.get("Item")
            if item:
                return from_dynamodb(item)
            return None
        item = self._mem_listings.get(item_id)
        return dict(item) if item else None

    # --- BOOKINGS (TravelGo_Bookings, PK: booking_id) ---

    def create_booking(self, booking: dict[str, Any]) -> None:
        if self.aws_active:
            self.bookings_table.put_item(Item=to_dynamodb(booking))
        else:
            with self.lock:
                self._mem_bookings[booking["booking_id"]] = dict(booking)

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        if self.aws_active:
            resp = self.bookings_table.get_item(Key={"booking_id": booking_id})
            item = resp.get("Item")
            return from_dynamodb(item) if item else None
        item = self._mem_bookings.get(booking_id)
        return dict(item) if item else None

    def get_user_bookings(self, user_email: str) -> list[dict[str, Any]]:
        user_email = user_email.strip().lower()
        if self.aws_active:
            items: list[dict[str, Any]] = []
            fe = Attr("user_email").eq(user_email)
            resp = self.bookings_table.scan(FilterExpression=fe)
            items.extend(from_dynamodb(resp.get("Items", [])))
            while "LastEvaluatedKey" in resp:
                resp = self.bookings_table.scan(
                    FilterExpression=fe,
                    ExclusiveStartKey=resp["LastEvaluatedKey"],
                )
                items.extend(from_dynamodb(resp.get("Items", [])))
        else:
            items = [
                dict(b)
                for b in self._mem_bookings.values()
                if b.get("user_email") == user_email
            ]
        items.sort(key=lambda b: b.get("created_at", ""), reverse=True)
        return items

    def get_booked_bus_seats(self, item_id: str, travel_date: str) -> list[str]:
        """Return all CONFIRMED reserved seat IDs for a given bus and travel date."""
        booked: set[str] = set()
        if self.aws_active:
            fe = (
                Attr("service_type").eq("bus")
                & Attr("item_id").eq(item_id)
                & Attr("travel_date").eq(travel_date)
                & Attr("status").eq("CONFIRMED")
            )
            resp = self.bookings_table.scan(FilterExpression=fe)
            rows = from_dynamodb(resp.get("Items", []))
            while "LastEvaluatedKey" in resp:
                resp = self.bookings_table.scan(
                    FilterExpression=fe,
                    ExclusiveStartKey=resp["LastEvaluatedKey"],
                )
                rows.extend(from_dynamodb(resp.get("Items", [])))
        else:
            rows = [
                b
                for b in self._mem_bookings.values()
                if b.get("service_type") == "bus"
                and b.get("item_id") == item_id
                and b.get("travel_date") == travel_date
                and b.get("status") == "CONFIRMED"
            ]

        for row in rows:
            for seat in row.get("seats", []):
                booked.add(str(seat).upper())
        return sorted(booked)

    def cancel_booking(self, booking_id: str, cancelled_at: str) -> dict[str, Any] | None:
        if self.aws_active:
            resp = self.bookings_table.update_item(
                Key={"booking_id": booking_id},
                UpdateExpression="SET #s = :cancelled, cancelled_at = :ts",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":cancelled": "CANCELLED",
                    ":ts": cancelled_at,
                },
                ReturnValues="ALL_NEW",
            )
            item = resp.get("Attributes")
            return from_dynamodb(item) if item else None

        with self.lock:
            booking = self._mem_bookings.get(booking_id)
            if not booking:
                return None
            booking["status"] = "CANCELLED"
            booking["cancelled_at"] = cancelled_at
            return dict(booking)

    # --- HISTORY (TravelGo_History, PK: history_id) ---

    def add_history(self, entry: dict[str, Any]) -> None:
        if self.aws_active:
            self.history_table.put_item(Item=to_dynamodb(entry))
        else:
            with self.lock:
                self._mem_history[entry["history_id"]] = dict(entry)

    def get_user_history(self, user_email: str) -> list[dict[str, Any]]:
        user_email = user_email.strip().lower()
        if self.aws_active:
            items: list[dict[str, Any]] = []
            fe = Attr("user_email").eq(user_email)
            resp = self.history_table.scan(FilterExpression=fe)
            items.extend(from_dynamodb(resp.get("Items", [])))
            while "LastEvaluatedKey" in resp:
                resp = self.history_table.scan(
                    FilterExpression=fe,
                    ExclusiveStartKey=resp["LastEvaluatedKey"],
                )
                items.extend(from_dynamodb(resp.get("Items", [])))
        else:
            items = [
                dict(h)
                for h in self._mem_history.values()
                if h.get("user_email") == user_email
            ]
        items.sort(key=lambda h: h.get("timestamp", ""), reverse=True)
        return items

    # --- AMAZON SNS NOTIFICATIONS ---

    def send_sns_notification(self, subject: str, message: str, event_type: str) -> bool:
        """
        Publish booking / cancellation notifications to Amazon SNS Topic.
        Returns True if actually published to AWS SNS, False if logged in local/dev mode.
        """
        if self.sns_active and self.sns_client and SNS_TOPIC_ARN:
            try:
                self.sns_client.publish(
                    TopicArn=SNS_TOPIC_ARN,
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes={
                        "event_type": {
                            "DataType": "String",
                            "StringValue": event_type,
                        }
                    },
                )
                logger.info("Published SNS notification [%s]: %s", event_type, subject)
                return True
            except (ClientError, BotoCoreError) as exc:
                logger.error("Failed to publish SNS notification: %s", exc)
                return False

        logger.info("[SNS PREVIEW - %s] %s\n%s", event_type, subject, message)
        return False


# Instantiate unified storage layer
storage = TravelGoStorage()

# ---------------------------------------------------------------------------
# Auth & CSRF Helpers
# ---------------------------------------------------------------------------

def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(24)
        session["_csrf_token"] = token
    return token


def verify_csrf() -> bool:
    session_token = session.get("_csrf_token", "")
    form_token = request.form.get("csrf_token", "")
    return bool(session_token and form_token and hmac.compare_digest(session_token, form_token))


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_email"):
            flash("Please log in to continue with your booking.", "warning")
            return redirect(url_for("login", next=request.full_path))
        return fn(*args, **kwargs)
    return wrapper


def build_notification_body(booking: dict[str, Any], action: str) -> tuple[str, str]:
    """Create readable SNS email subject and body for bookings and cancellations."""
    is_cancel = action == "CANCELLED"
    verb = "Cancelled" if is_cancel else "Confirmed"
    subject = f"TravelGo Booking {verb} - {booking['booking_id']}"

    route_line = (
        f"City: {booking['city']}"
        if booking["service_type"] == "hotel"
        else f"Route: {booking['origin']} -> {booking['destination']}"
    )
    extra_line = ""
    if booking["service_type"] == "bus":
        extra_line = f"Seats: {', '.join(booking.get('seats', []))}"
    elif booking["service_type"] == "hotel":
        extra_line = f"Stay: {booking.get('nights', 1)} night(s) | Guests: {booking.get('passengers', 1)}"
    else:
        extra_line = f"Passengers: {booking.get('passengers', 1)}"

    body = (
        f"Hello {booking['passenger_name']},\n\n"
        f"Your TravelGo reservation has been {verb.upper()}.\n"
        f"----------------------------------------------\n"
        f"Booking ID   : {booking['booking_id']}\n"
        f"Service Type : {booking['service_type'].title()}\n"
        f"Provider     : {booking['item_name']} ({booking['operator']})\n"
        f"{route_line}\n"
        f"Travel Date  : {booking['travel_date']}\n"
        f"{extra_line}\n"
        f"Total Amount : ${booking['total_price']:.2f}\n"
        f"Status       : {booking['status']}\n"
        f"User Email   : {booking['user_email']}\n"
        f"----------------------------------------------\n"
        f"{'Your reserved seats (if applicable) have been released immediately.' if is_cancel else 'Thank you for booking with TravelGo! Show this Booking ID at boarding or check-in.'}\n\n"
        f"Safe travels,\n"
        f"The TravelGo Cloud Platform"
    )
    return subject, body


def filter_listings(
    listings: list[dict[str, Any]],
    service_type: str = "",
    origin: str = "",
    destination: str = "",
    city: str = "",
    category: str = "",
    query: str = "",
    sort_by: str = "recommended",
) -> list[dict[str, Any]]:
    """Filter and sort listings across buses, trains, flights, and hotels."""
    results = list(listings)

    if service_type in SERVICE_TYPES:
        results = [x for x in results if x.get("service_type") == service_type]

    if query:
        q = query.strip().lower()
        results = [
            x
            for x in results
            if q in x.get("name", "").lower()
            or q in x.get("operator", "").lower()
            or q in x.get("origin", "").lower()
            or q in x.get("destination", "").lower()
            or q in x.get("city", "").lower()
            or q in x.get("description", "").lower()
        ]

    if service_type == "hotel":
        city_filter = (city or destination or origin).strip().lower()
        if city_filter:
            results = [x for x in results if city_filter in x.get("city", "").lower()]
        if category in ("luxury", "budget"):
            results = [x for x in results if x.get("category") == category]
    else:
        if origin:
            o = origin.strip().lower()
            results = [x for x in results if o in x.get("origin", "").lower()]
        if destination:
            d = destination.strip().lower()
            results = [x for x in results if d in x.get("destination", "").lower()]
        if category and category != "all":
            results = [x for x in results if x.get("category") == category]

    if sort_by == "price_asc":
        results.sort(key=lambda x: x.get("price", 0))
    elif sort_by == "price_desc":
        results.sort(key=lambda x: x.get("price", 0), reverse=True)
    elif sort_by == "rating":
        results.sort(key=lambda x: x.get("rating", 0), reverse=True)
    else:
        results.sort(key=lambda x: (-x.get("rating", 0), x.get("price", 0)))

    return results


@app.context_processor
def inject_globals() -> dict[str, Any]:
    all_items = storage.get_all_listings()
    cities = sorted(
        {
            loc
            for item in all_items
            for loc in (item.get("origin"), item.get("destination"), item.get("city"))
            if loc
        }
    )
    return {
        "csrf_token": get_csrf_token,
        "current_user_email": session.get("user_email"),
        "current_user_name": session.get("user_name"),
        "aws_active": storage.aws_active,
        "sns_active": storage.sns_active,
        "aws_region": AWS_REGION,
        "storage_reason": storage.mode_reason,
        "default_date": default_travel_date(),
        "today_date": date.today().isoformat(),
        "all_cities": cities,
        "service_meta": SERVICE_TYPES,
    }


# ---------------------------------------------------------------------------
# Public Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    all_items = storage.get_all_listings()
    luxury_hotels = [x for x in all_items if x["service_type"] == "hotel" and x["category"] == "luxury"][:2]
    budget_hotels = [x for x in all_items if x["service_type"] == "hotel" and x["category"] == "budget"][:2]
    counts = {
        stype: sum(1 for x in all_items if x["service_type"] == stype)
        for stype in SERVICE_TYPES
    }
    return render_template(
        "index.html",
        featured_hotels=luxury_hotels + budget_hotels,
        counts=counts,
    )


@app.route("/health")
def health():
    return jsonify(
        {
            "status": "ok",
            "service": "TravelGo",
            "storage_mode": "dynamodb" if storage.aws_active else "local_demo",
            "sns_configured": storage.sns_active,
            "aws_region": AWS_REGION,
            "tables": {
                "users": USERS_TABLE_NAME,
                "bookings": BOOKINGS_TABLE_NAME,
                "history": HISTORY_TABLE_NAME,
                "listings": LISTINGS_TABLE_NAME,
            },
        }
    )


@app.route("/search")
def search():
    service_type = request.args.get("type", "bus").strip().lower()
    if service_type not in (*SERVICE_TYPES.keys(), "all"):
        service_type = "all"

    origin = request.args.get("origin", "").strip()
    destination = request.args.get("destination", "").strip()
    city = request.args.get("city", "").strip()
    category = request.args.get("category", "all").strip().lower()
    query = request.args.get("q", "").strip()
    sort_by = request.args.get("sort", "recommended").strip().lower()
    travel_date = request.args.get("date", default_travel_date()).strip() or default_travel_date()

    all_items = storage.get_all_listings()
    results = filter_listings(
        all_items,
        service_type="" if service_type == "all" else service_type,
        origin=origin,
        destination=destination,
        city=city,
        category=category,
        query=query,
        sort_by=sort_by,
    )

    # Compute live available seat counts for buses on the chosen travel_date
    for item in results:
        if item.get("service_type") == "bus":
            booked = storage.get_booked_bus_seats(item["item_id"], travel_date)
            item["booked_count"] = len(booked)
            item["available_seats"] = max(0, int(item.get("total_seats", 32)) - len(booked))

    return render_template(
        "search.html",
        results=results,
        service_type=service_type,
        origin=origin,
        destination=destination,
        city=city,
        category=category,
        query=query,
        sort_by=sort_by,
        travel_date=travel_date,
    )


@app.route("/api/listings")
def api_listings():
    service_type = request.args.get("type", "").strip().lower()
    category = request.args.get("category", "all").strip().lower()
    city = request.args.get("city", "").strip()
    origin = request.args.get("origin", "").strip()
    destination = request.args.get("destination", "").strip()
    query = request.args.get("q", "").strip()
    sort_by = request.args.get("sort", "recommended").strip().lower()

    results = filter_listings(
        storage.get_all_listings(),
        service_type=service_type,
        origin=origin,
        destination=destination,
        city=city,
        category=category,
        query=query,
        sort_by=sort_by,
    )
    return jsonify({"count": len(results), "items": results})


@app.route("/api/seats/<item_id>")
def api_seats(item_id: str):
    travel_date = request.args.get("date", default_travel_date()).strip() or default_travel_date()
    item = storage.get_listing(item_id)
    if not item or item.get("service_type") != "bus":
        return jsonify({"error": "Bus not found"}), 404
    booked = storage.get_booked_bus_seats(item_id, travel_date)
    return jsonify(
        {
            "item_id": item_id,
            "travel_date": travel_date,
            "total_seats": item.get("total_seats", 32),
            "booked_seats": booked,
            "available_count": max(0, int(item.get("total_seats", 32)) - len(booked)),
        }
    )


# ---------------------------------------------------------------------------
# Authentication Routes
# ---------------------------------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_email"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        if not verify_csrf():
            flash("Invalid form token. Please try again.", "error")
            return redirect(url_for("register"))

        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(full_name) < 2:
            flash("Please enter your full name.", "error")
        elif "@" not in email or "." not in email:
            flash("Please provide a valid email address.", "error")
        elif len(password) < 6:
            flash("Password must be at least 6 characters long.", "error")
        elif password != confirm_password:
            flash("Passwords do not match.", "error")
        elif storage.get_user(email):
            flash("An account with this email already exists. Please log in.", "warning")
            return redirect(url_for("login"))
        else:
            user_record = {
                "email": email,
                "full_name": full_name,
                "phone": phone,
                "password_hash": generate_password_hash(password),
                "created_at": utc_now_iso(),
            }
            try:
                storage.create_user(user_record)
                session["user_email"] = email
                session["user_name"] = full_name
                session["user_phone"] = phone
                flash(f"Welcome to TravelGo, {full_name}! Your account is ready.", "success")
                return redirect(url_for("dashboard"))
            except (ClientError, ValueError) as exc:
                logger.warning("Registration error for %s: %s", email, exc)
                flash("Could not create account. This email may already be registered.", "error")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_email"):
        return redirect(url_for("dashboard"))

    next_url = request.args.get("next", "")

    if request.method == "POST":
        if not verify_csrf():
            flash("Invalid form token. Please try again.", "error")
            return redirect(url_for("login"))

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        next_url = request.form.get("next", "")

        user = storage.get_user(email)
        if not user or not check_password_hash(user.get("password_hash", ""), password):
            flash("Invalid email or password. Please try again.", "error")
            return render_template("login.html", next_url=next_url, email=email)

        session["user_email"] = user["email"]
        session["user_name"] = user.get("full_name", email.split("@")[0])
        session["user_phone"] = user.get("phone", "")
        flash(f"Welcome back, {session['user_name']}!", "success")

        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        return redirect(url_for("dashboard"))

    return render_template("login.html", next_url=next_url)


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out safely.", "info")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Booking Routes (Bus Seat Picker, Trains, Flights, Hotels, Summary & Cancel)
# ---------------------------------------------------------------------------

@app.route("/bus/<item_id>/seats")
def bus_seats(item_id: str):
    item = storage.get_listing(item_id)
    if not item or item.get("service_type") != "bus":
        abort(404)

    travel_date = request.args.get("date", default_travel_date()).strip() or default_travel_date()
    booked_seats = storage.get_booked_bus_seats(item_id, travel_date)
    seat_rows = generate_bus_seat_map()
    available_count = max(0, int(item.get("total_seats", 32)) - len(booked_seats))

    return render_template(
        "seats.html",
        item=item,
        travel_date=travel_date,
        seat_rows=seat_rows,
        booked_seats=booked_seats,
        available_count=available_count,
        max_seats=MAX_SEATS_PER_BOOKING,
    )


@app.route("/book/<item_id>", methods=["GET", "POST"])
def book_item(item_id: str):
    item = storage.get_listing(item_id)
    if not item:
        abort(404)

    if request.method == "GET":
        if item["service_type"] == "bus":
            return redirect(
                url_for("bus_seats", item_id=item_id, date=request.args.get("date", default_travel_date()))
            )
        travel_date = request.args.get("date", default_travel_date()).strip() or default_travel_date()
        return render_template("book.html", item=item, travel_date=travel_date)

    # POST requires authenticated user
    if not session.get("user_email"):
        flash("Please log in to confirm your reservation.", "warning")
        redirect_target = (
            url_for("bus_seats", item_id=item_id, date=request.form.get("travel_date", default_travel_date()))
            if item["service_type"] == "bus"
            else url_for("book_item", item_id=item_id, date=request.form.get("travel_date", default_travel_date()))
        )
        return redirect(url_for("login", next=redirect_target))

    if not verify_csrf():
        flash("Session verification failed. Please resubmit your booking.", "error")
        return redirect(url_for("search", type=item["service_type"]))

    travel_date = request.form.get("travel_date", default_travel_date()).strip() or default_travel_date()
    passenger_name = request.form.get("passenger_name", "").strip() or session.get("user_name", "")
    passenger_phone = request.form.get("passenger_phone", "").strip() or session.get("user_phone", "")
    special_requests = request.form.get("special_requests", "").strip()[:300]

    try:
        date.fromisoformat(travel_date)
    except ValueError:
        flash("Please choose a valid travel date.", "error")
        return redirect(request.referrer or url_for("search", type=item["service_type"]))

    if not passenger_name:
        flash("Please enter the primary passenger or guest name.", "error")
        return redirect(request.referrer or url_for("search", type=item["service_type"]))

    unit_price = float(item["price"])
    selected_seats: list[str] = []
    passengers = 1
    nights = 0
    total_price = unit_price

    if item["service_type"] == "bus":
        raw_seats = request.form.get("selected_seats", "")
        selected_seats = sorted({s.strip().upper() for s in raw_seats.split(",") if s.strip()})
        valid_seat_ids = {f"{r}{c}" for r in range(1, BUS_ROWS + 1) for c in BUS_COLS}

        if not selected_seats:
            flash("Please select at least one seat before confirming your bus booking.", "error")
            return redirect(url_for("bus_seats", item_id=item_id, date=travel_date))
        if len(selected_seats) > MAX_SEATS_PER_BOOKING:
            flash(f"You can reserve up to {MAX_SEATS_PER_BOOKING} seats per booking.", "error")
            return redirect(url_for("bus_seats", item_id=item_id, date=travel_date))
        if any(s not in valid_seat_ids for s in selected_seats):
            flash("One or more selected seats are invalid.", "error")
            return redirect(url_for("bus_seats", item_id=item_id, date=travel_date))

        already_booked = set(storage.get_booked_bus_seats(item_id, travel_date))
        conflicts = sorted(already_booked.intersection(selected_seats))
        if conflicts:
            flash(
                f"Seat(s) {', '.join(conflicts)} were just reserved by another traveler. Please pick different seats.",
                "error",
            )
            return redirect(url_for("bus_seats", item_id=item_id, date=travel_date))

        passengers = len(selected_seats)
        total_price = round(unit_price * passengers, 2)

    elif item["service_type"] == "hotel":
        try:
            nights = max(1, min(30, int(request.form.get("nights", "1"))))
            passengers = max(1, min(6, int(request.form.get("passengers", "2"))))
        except ValueError:
            flash("Please enter valid nights and guest numbers.", "error")
            return redirect(url_for("book_item", item_id=item_id, date=travel_date))
        total_price = round(unit_price * nights, 2)

    else:
        # Train or Flight
        try:
            passengers = max(1, min(9, int(request.form.get("passengers", "1"))))
        except ValueError:
            flash("Please enter a valid passenger count.", "error")
            return redirect(url_for("book_item", item_id=item_id, date=travel_date))
        total_price = round(unit_price * passengers, 2)

    booking_prefix = item["service_type"][:3].upper()
    booking_id = f"TG-{booking_prefix}-{uuid.uuid4().hex[:6].upper()}"
    now_str = utc_now_iso()

    booking_record: dict[str, Any] = {
        "booking_id": booking_id,
        "user_email": session["user_email"],
        "service_type": item["service_type"],
        "item_id": item["item_id"],
        "item_name": item["name"],
        "operator": item["operator"],
        "origin": item.get("origin", ""),
        "destination": item.get("destination", ""),
        "city": item.get("city", ""),
        "category": item.get("category", ""),
        "travel_date": travel_date,
        "departure_time": item.get("departure_time", ""),
        "arrival_time": item.get("arrival_time", ""),
        "seats": selected_seats,
        "passengers": passengers,
        "nights": nights,
        "unit_price": unit_price,
        "total_price": total_price,
        "status": "CONFIRMED",
        "passenger_name": passenger_name,
        "passenger_phone": passenger_phone,
        "special_requests": special_requests,
        "sns_notified": False,
        "created_at": now_str,
        "cancelled_at": "",
    }

    subject, body = build_notification_body(booking_record, "BOOKED")
    sns_sent = storage.send_sns_notification(subject, body, "BOOKING_CONFIRMED")
    booking_record["sns_notified"] = sns_sent

    storage.create_booking(booking_record)

    if item["service_type"] == "bus":
        summary_text = f"Booked {item['name']} ({item['origin']} -> {item['destination']}) seats {', '.join(selected_seats)}"
    elif item["service_type"] == "hotel":
        summary_text = f"Booked {item['name']} ({item['city']}) for {nights} night(s)"
    else:
        summary_text = f"Booked {item['name']} ({item['origin']} -> {item['destination']}) for {passengers} passenger(s)"

    storage.add_history(
        {
            "history_id": f"HIS-{uuid.uuid4().hex[:8].upper()}",
            "user_email": session["user_email"],
            "booking_id": booking_id,
            "action": "BOOKED",
            "service_type": item["service_type"],
            "summary": summary_text,
            "amount": total_price,
            "timestamp": now_str,
        }
    )

    if sns_sent:
        flash(f"Booking {booking_id} confirmed! An Amazon SNS email notification has been sent.", "success")
    else:
        flash(f"Booking {booking_id} confirmed and saved! Check your summary below.", "success")

    return redirect(url_for("booking_summary", booking_id=booking_id))


@app.route("/booking/<booking_id>")
@login_required
def booking_summary(booking_id: str):
    booking = storage.get_booking(booking_id)
    if not booking or booking.get("user_email") != session.get("user_email"):
        flash("Booking not found or you do not have permission to view it.", "error")
        return redirect(url_for("dashboard"))
    return render_template("summary.html", booking=booking)


@app.route("/booking/<booking_id>/cancel", methods=["POST"])
@login_required
def cancel_booking(booking_id: str):
    if not verify_csrf():
        flash("Invalid request token. Please try again.", "error")
        return redirect(url_for("booking_summary", booking_id=booking_id))

    booking = storage.get_booking(booking_id)
    if not booking or booking.get("user_email") != session.get("user_email"):
        flash("Booking not found or access denied.", "error")
        return redirect(url_for("dashboard"))

    if booking.get("status") == "CANCELLED":
        flash("This booking is already cancelled.", "info")
        return redirect(url_for("booking_summary", booking_id=booking_id))

    now_str = utc_now_iso()
    updated = storage.cancel_booking(booking_id, now_str) or dict(booking, status="CANCELLED", cancelled_at=now_str)

    subject, body = build_notification_body(updated, "CANCELLED")
    sns_sent = storage.send_sns_notification(subject, body, "BOOKING_CANCELLED")

    storage.add_history(
        {
            "history_id": f"HIS-{uuid.uuid4().hex[:8].upper()}",
            "user_email": session["user_email"],
            "booking_id": booking_id,
            "action": "CANCELLED",
            "service_type": updated["service_type"],
            "summary": f"Cancelled {updated['item_name']} ({booking_id})",
            "amount": updated["total_price"],
            "timestamp": now_str,
        }
    )

    if sns_sent:
        flash(f"Booking {booking_id} cancelled. Cancellation alert sent via Amazon SNS.", "info")
    else:
        flash(f"Booking {booking_id} has been cancelled and any bus seats are released.", "info")

    return redirect(url_for("booking_summary", booking_id=booking_id))


@app.route("/dashboard")
@login_required
def dashboard():
    user_email = session["user_email"]
    bookings = storage.get_user_bookings(user_email)
    history = storage.get_user_history(user_email)

    confirmed = [b for b in bookings if b.get("status") == "CONFIRMED"]
    cancelled = [b for b in bookings if b.get("status") == "CANCELLED"]
    total_spent = sum(float(b.get("total_price", 0)) for b in confirmed)

    stats = {
        "total": len(bookings),
        "confirmed": len(confirmed),
        "cancelled": len(cancelled),
        "spent": round(total_spent, 2),
    }

    return render_template(
        "dashboard.html",
        bookings=bookings,
        history=history,
        stats=stats,
    )


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def page_not_found(_err):
    return render_template("error.html", code=404, title="Page Not Found", message="We couldn't find the route or reservation you were looking for."), 404


@app.errorhandler(500)
def internal_error(_err):
    return render_template("error.html", code=500, title="Something Went Wrong", message="An unexpected server error occurred. Please try again in a moment."), 500


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if "--seed" in sys.argv:
        print(f"Seeding DynamoDB table '{LISTINGS_TABLE_NAME}' in region '{AWS_REGION}'...")
        count = storage.seed_dynamodb_listings()
        print(f"Done! Inserted {count} listings.")
        sys.exit(0)

    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "0.0.0.0")
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"

    print("=" * 64)
    print("  TravelGo Cloud Travel Booking Platform")
    print(f"  URL         : http://127.0.0.1:{port}")
    print(f"  Storage     : {storage.mode_reason}")
    print(f"  Amazon SNS  : {'ENABLED (' + SNS_TOPIC_ARN + ')' if storage.sns_active else 'LOG-ONLY (set SNS_TOPIC_ARN to enable)'}")
    print("=" * 64)

    app.run(host=host, port=port, debug=debug)
