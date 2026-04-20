"""
find_customers.py — znajduje firmy wynajmu sprzętu budowlanego i wysyła im pitch o NoweBudowy.pl

Uruchomienie:
    python find_customers.py --dry-run        # podgląd bez wysyłki
    python find_customers.py                  # szuka emaili i wysyła
    python find_customers.py --only-enrich    # tylko szuka emaili, nie wysyła
"""

import os
import json
import argparse
import httpx
from dotenv import load_dotenv

load_dotenv()

SUPABASE_URL = "https://zfnwzybadoamfdxmvlru.supabase.co"
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Inpmbnd6eWJhZG9hbWZkeG12bHJ1Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3NjgwNDEzMDYsImV4cCI6MjA4MzYxNzMwNn0.zWOjD3dPCtGOyDCbXUSzb8B7VcyST-Y0imIwh7nc9Gs")
ACCOUNT_ID = "79f1bb91-7eb2-4f2e-a1c0-cb5302913e43"
TEMPLATE_ID = "fdc24c2b-8009-4aff-ad9c-44cc66d3fd1c"

H = {
    "apikey": SUPABASE_ANON_KEY,
    "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
    "Content-Type": "application/json",
}

# Firmy sprzętowe — znane z rynku + typy do wyszukania
# Format: (nazwa, województwo) — scraper znajdzie email przez stronę/KRS
TARGET_COMPANIES = [
    # Wynajem koparek / maszyn ziemnych
    ("Rent4Build", "mazowieckie"),
    ("Loxam Polska", "mazowieckie"),
    ("Kiloutou Polska", "mazowieckie"),
    ("Cramo Polska", "mazowieckie"),
    ("Ramirent Polska", "mazowieckie"),
    ("Sunbelt Rentals Polska", "mazowieckie"),
    ("Heger Wynajem Maszyn", "małopolskie"),
    ("Baumix", "śląskie"),
    ("Pol-Masz", "wielkopolskie"),
    ("Agroma Wynajem", "łódzkie"),
    ("TM Maszyny", "mazowieckie"),
    ("Agrimax", "kujawsko-pomorskie"),
    ("Hydro-Technika", "dolnośląskie"),
    ("Megamaszyny", "mazowieckie"),
    ("BudoWynajem", "małopolskie"),
    # Wynajem dźwigów
    ("Dźwigi Budowlane Kowalski", "śląskie"),
    ("Żuraw Serwis", "mazowieckie"),
    ("Tower Crane Polska", "mazowieckie"),
    ("Dźwig Centrum", "wielkopolskie"),
    ("Kran Service Polska", "mazowieckie"),
    # Rusztowania
    ("Layher Polska", "mazowieckie"),
    ("Plettac Polska", "mazowieckie"),
    ("Scafit Polska", "mazowieckie"),
    ("Rux Rusztowania", "dolnośląskie"),
    ("Wynajem Rusztowań Nowak", "małopolskie"),
    ("Rusztowania Pro", "śląskie"),
    ("Fast Scaffold", "mazowieckie"),
    # Zwyżki / podnośniki
    ("Genie Polska", "mazowieckie"),
    ("JLG Polska", "mazowieckie"),
    ("Iteco Maszyny", "mazowieckie"),
    ("Zwyżki Serwis", "śląskie"),
    ("Podnosniki.pl", "mazowieckie"),
    ("Lift Wynajem", "wielkopolskie"),
    # Pompy do betonu
    ("Schwing Stetter Polska", "mazowieckie"),
    ("Putzmeister Polska", "mazowieckie"),
    ("Betonpompa Serwis", "mazowieckie"),
    ("Pompa Beton Polska", "śląskie"),
    # Mieszalniki / betoniarnie
    ("Bibko Polska", "mazowieckie"),
    ("Frumecar Polska", "mazowieckie"),
    # Dostawcy materiałów
    ("Blachy Pruszyński", "mazowieckie"),
    ("Ruukki Polska", "mazowieckie"),
    ("Kingspan Polska", "mazowieckie"),
    ("Isover Polska", "mazowieckie"),
    ("Rockwool Polska", "mazowieckie"),
    ("Wiśniowski", "małopolskie"),
    ("Fakro", "małopolskie"),
    ("Velux Polska", "mazowieckie"),
    ("Röben Polska", "wielkopolskie"),
    ("Wienerberger Polska", "mazowieckie"),
]


def find_or_create_prospect(client: httpx.Client, nazwa: str, wojewodztwo: str) -> dict | None:
    """Sprawdza czy firma już jest w DB, jeśli nie — dodaje ją."""
    # Check existing
    r = client.get(
        f"{SUPABASE_URL}/rest/v1/investors?nazwa=ilike.{nazwa[:40]}*&select=id,nazwa,email,marketing_status",
        headers=H
    )
    if r.status_code == 200 and r.json():
        return r.json()[0]

    # Create new investor record
    r = client.post(
        f"{SUPABASE_URL}/rest/v1/investors",
        headers={**H, "Prefer": "return=representation"},
        json={
            "nazwa": nazwa,
            "investor_type": "private_company",
            "marketing_status": "allowed",
        }
    )
    if r.status_code in (200, 201):
        data = r.json()
        return data[0] if isinstance(data, list) else data
    return None


def enrich_company(client: httpx.Client, investor: dict, wojewodztwo: str) -> str | None:
    """Wywołuje scrape-dual-path żeby znaleźć email firmy."""
    try:
        r = client.post(
            f"{SUPABASE_URL}/functions/v1/scrape-dual-path",
            headers=H,
            json={
                "investorId": investor["id"],
                "companyName": investor["nazwa"],
                "wojewodztwo": wojewodztwo,
                "investorType": "private_company",
            },
            timeout=60,
        )
        if r.status_code >= 400:
            return None
        # Re-fetch email
        r2 = client.get(
            f"{SUPABASE_URL}/rest/v1/investors?id=eq.{investor['id']}&select=email",
            headers=H
        )
        data = r2.json()
        return (data[0].get("email") if data else None)
    except Exception as e:
        print(f"     ⚠️  scrape error: {e}")
        return None


def send_pitch(client: httpx.Client, investor: dict, wojewodztwo: str, dry_run: bool) -> bool:
    """Wysyła email pitchujący NoweBudowy.pl."""
    if dry_run:
        print(f"     [DRY RUN] → {investor['email']}")
        return True
    try:
        r = client.post(
            f"{SUPABASE_URL}/functions/v1/send-emails",
            headers=H,
            json={
                "account_id": ACCOUNT_ID,
                "template_id": TEMPLATE_ID,
                "subject": "Nowe pozwolenia budowlane w {{wojewodztwo}} — czy to Wasi klienci?",
                "body": "Dzień dobry,\n\nprowadzę serwis który codziennie importuje nowe pozwolenia na budowę z całej Polski (dane GUNB).\n\nPomyślałem że dla firmy takiej jak Wasza — zanim inwestor zacznie szukać sprzętu, Wy już wiecie że budowa rusza.\n\nAktualnie testuję dostęp z kilkoma firmami z {{wojewodztwo}} w zamian za feedback. Bez opłat, bez zobowiązań.\n\nJeśli chcecie zobaczyć jak to wygląda — odpiszcie, wyślę dostęp.\n\nMarcin Szwarc\nNoweBudowy.pl",
                "recipients": [{
                    "investor_id": investor["id"],
                    "email": investor["email"],
                    "nazwa": investor["nazwa"],
                    "wojewodztwo": wojewodztwo,
                    "miasto": "",
                    "numer_decyzji": "",
                }],
                "is_html": False,
                "skip_marketing_check": False,
            },
            timeout=30,
        )
        data = r.json()
        return data.get("sent", 0) > 0
    except Exception as e:
        print(f"     ❌ send error: {e}")
        return False


def run(dry_run: bool, only_enrich: bool):
    print(f"\n{'='*55}")
    print(f"🎯 NoweBudowy — szukanie klientów")
    if dry_run: print("🔍 DRY RUN")
    print(f"{'='*55}\n")

    found_email, sent, skipped_no_email, already_have = 0, 0, 0, 0

    with httpx.Client(timeout=30) as client:
        for i, (nazwa, woj) in enumerate(TARGET_COMPANIES):
            print(f"[{i+1}/{len(TARGET_COMPANIES)}] {nazwa[:45]}")

            investor = find_or_create_prospect(client, nazwa, woj)
            if not investor:
                print(f"     ❌ nie można dodać do DB\n")
                continue

            email = investor.get("email")

            if not email:
                print(f"     🔎 brak emaila — szukam...")
                if not dry_run:
                    email = enrich_company(client, investor, woj)
                    if email:
                        investor["email"] = email
                        found_email += 1
                        print(f"     ✅ znaleziono: {email}")
                    else:
                        print(f"     ❌ nie znaleziono emaila")
                        skipped_no_email += 1
                        print()
                        continue
                else:
                    skipped_no_email += 1
                    print()
                    continue
            else:
                already_have += 1
                print(f"     📧 ma email: {email}")

            if not only_enrich:
                ok = send_pitch(client, investor, woj, dry_run)
                if ok:
                    sent += 1
                    print(f"     ✉️  pitch wysłany")
                else:
                    print(f"     ⚠️  nie wysłano")
            print()

    print(f"\n{'='*55}")
    print(f"✅ Emaile znalezione: {found_email} | Już miały: {already_have}")
    print(f"✉️  Pitch wysłany: {sent} | Brak emaila: {skipped_no_email}")
    print(f"{'='*55}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only-enrich", action="store_true", help="Tylko znajdź emaile, nie wysyłaj")
    args = parser.parse_args()
    run(dry_run=args.dry_run, only_enrich=args.only_enrich)
