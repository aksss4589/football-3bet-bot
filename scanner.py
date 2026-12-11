import os
import requests
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
API_KEY = os.environ["API_FOOTBALL_KEY"]
SB_URL = os.environ["SUPABASE_URL"].rstrip("/")
SB_KEY = os.environ["SUPABASE_KEY"]
NTFY = os.environ["NTFY_TOPIC"]

AF_HEADERS = {"x-apisports-key": API_KEY}
SB_HEADERS = {
    "apikey": SB_KEY,
    "Authorization": f"Bearer {SB_KEY}",
    "Content-Type": "application/json",
    "Prefer": "resolution=merge-duplicates"
}

TARGET_LEAGUES = {39, 78, 79, 135, 140, 61, 88, 307, 40, 2, 3, 848}

def notify(title, msg, priority="default"):
    url = "https://" + "ntfy.sh/" + NTFY
    requests.post(
        url,
        data=msg.encode("utf-8"),
        headers={"Title": title.encode("utf-8"), "Priority": priority}
    )

def get_bankroll():
    r = requests.get(f"{SB_URL}/rest/v1/bankroll_state?id=eq.1", headers=SB_HEADERS).json()
    return r[0] if r else {"current_balance": 5000, "unit_ratio": 0.5}

def morning_scan():
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    af_url = "https://" + "v3.football.api-sports.io/fixtures?date=" + today_str
    res = requests.get(af_url, headers=AF_HEADERS).json()
    shortlist = []
    for f in res.get("response", []):
        if f["league"]["id"] not in TARGET_LEAGUES:
            continue
        fid = f["fixture"]["id"]
        name = f"{f['teams']['home']['name']} vs {f['teams']['away']['name']}"
        ko_utc = datetime.fromisoformat(f["fixture"]["date"])
        ko_ist = ko_utc.astimezone(IST).strftime("%I:%M %p IST")
        
        requests.post(f"{SB_URL}/rest/v1/tracked_matches", headers=SB_HEADERS, json={
            "fixture_id": fid,
            "match_name": name,
            "league": f["league"]["name"],
            "kickoff_ist": ko_ist,
            "kickoff_utc": ko_utc.isoformat(),
            "status": "SCHEDULED"
        })
        shortlist.append(f"• {name} ({ko_ist})")

    if shortlist:
        notify("Today's Football Radar", "\n".join(shortlist[:12]))
    else:
        notify("Today's Football Radar", "No target league fixtures scheduled today.")

def live_watchdog():
    now_utc = datetime.now(timezone.utc)
    matches = requests.get(
        f"{SB_URL}/rest/v1/tracked_matches?status=in.(SCHEDULED,ALERTED_15,ACTIVE_BET)",
        headers=SB_HEADERS
    ).json()
    if not matches:
        return

    bank = get_bankroll()
    budget = round(float(bank["current_balance"]) * float(bank["unit_ratio"]))

    for m in matches:
        fid = m["fixture_id"]
        ko = datetime.fromisoformat(m["kickoff_utc"])
        mins = (now_utc - ko).total_seconds() / 60.0

        # Surgical API windows: only call API at 14-21 mins (entry) or 112-135 mins (settlement)
        in_entry_window = (m["status"] in ("SCHEDULED", "ALERTED_15")) and (14 <= mins <= 22)
        in_settle_window = (m["status"] == "ACTIVE_BET") and (112 <= mins <= 135)
        if not (in_entry_window or in_settle_window):
            continue

        fx_url = "https://" + "v3.football.api-sports.io/fixtures?id=" + str(fid)
        fx = requests.get(fx_url, headers=AF_HEADERS).json().get("response", [])
        if not fx:
            continue
        fx = fx[0]
        status_short = fx["fixture"]["status"]["short"]
        elapsed = fx["fixture"]["status"]["elapsed"] or 0
        gh, ga = fx["goals"]["home"] or 0, fx["goals"]["away"] or 0

        if m["status"] == "SCHEDULED" and 14 <= elapsed <= 16:
            if gh == 0 and ga == 0:
                requests.patch(f"{SB_URL}/rest/v1/tracked_matches?fixture_id=eq.{fid}", headers=SB_HEADERS, json={"status": "ALERTED_15"})
                notify(f"GET READY (15' 0-0): {m['match_name']}", "Match is 0-0. Open your exchange—exact stakes arriving in 3 mins!", "high")
            else:
                requests.patch(f"{SB_URL}/rest/v1/tracked_matches?fixture_id=eq.{fid}", headers=SB_HEADERS, json={"status": "SKIPPED_EARLY_GOAL"})

        elif m["status"] in ("SCHEDULED", "ALERTED_15") and 17 <= elapsed <= 20:
            if gh == 0 and ga == 0:
                o1, o2, o3 = 1.75, 7.80, 3.85
                overround = (1/o1) + (1/o2) + (1/o3)
                loss_frac = max(0.012, (overround - 1) * 0.45)
                r_shield = budget * (1 - loss_frac)
                s1, s2 = round(r_shield / o1), round(r_shield / o2)
                s3 = max(0, budget - s1 - s2)
                pnl1, pnl2, pnl3 = round(s1*o1 - budget, 2), round(s2*o2 - budget, 2), round(s3*o3 - budget, 2)

                requests.patch(f"{SB_URL}/rest/v1/tracked_matches?fixture_id=eq.{fid}", headers=SB_HEADERS, json={
                    "status": "ALERTED_18", "o1": o1, "o2": o2, "o3": o3,
                    "s1": s1, "s2": s2, "s3": s3, "pnl1": pnl1, "pnl2": pnl2, "pnl3": pnl3
                })
                msg = f"1. Under 2.5: ₹{s1}\n2. BTTS No & O2.5: ₹{s2}\n3. BTTS Yes & O2.5: ₹{s3}\nVerify GO on your screen!"
                notify(f"PLACE BETS NOW — {m['match_name']}", msg, "urgent")
            else:
                requests.patch(f"{SB_URL}/rest/v1/tracked_matches?fixture_id=eq.{fid}", headers=SB_HEADERS, json={"status": "SKIPPED_EARLY_GOAL"})

        elif m["status"] == "ACTIVE_BET" and status_short in ("FT", "AET", "PEN"):
            total = gh + ga
            if total <= 2:
                outcome, pnl = "SHIELD_1", float(m["pnl1"])
            elif gh == 0 or ga == 0:
                outcome, pnl = "SHIELD_2", float(m["pnl2"])
            else:
                outcome, pnl = "SPEAR_WIN", float(m["pnl3"])

            new_bal = round(float(bank["current_balance"]) + pnl, 2)
            requests.patch(f"{SB_URL}/rest/v1/bankroll_state?id=eq.1", headers=SB_HEADERS, json={"current_balance": new_bal})
            requests.patch(f"{SB_URL}/rest/v1/tracked_matches?fixture_id=eq.{fid}", headers=SB_HEADERS, json={
                "status": "SETTLED", "final_score": f"{gh}-{ga}", "settlement_outcome": outcome, "realized_pnl": pnl
            })
            notify(f"SETTLED: {m['match_name']} ({gh}-{ga})", f"Result: {outcome} ({'+' if pnl>=0 else ''}₹{pnl})\nNew Balance: ₹{new_bal}", "high")

if __name__ == "__main__":
    mode = os.environ.get("RUN_MODE", "live")
    if mode == "morning":
        morning_scan()
    else:
        live_watchdog()
