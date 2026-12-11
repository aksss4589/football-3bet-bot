import os, time, requests
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
FD_KEY = os.environ["FOOTBALL_DATA_KEY"]
SB_URL = os.environ["SUPABASE_URL"].rstrip("/")
SB_KEY = os.environ["SUPABASE_KEY"]
NTFY = os.environ["NTFY_TOPIC"]

FD_HEADERS = {"X-Auth-Token": FD_KEY}
SB_HEADERS = {"apikey": SB_KEY, "Authorization": "Bearer " + SB_KEY, "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"}
TARGET_COMPS = {"PL", "BL1", "SA", "PD", "FL1", "DED", "ELC", "CL"}

def notify(title, msg, priority="default"):
    u = "https://" + "ntfy.sh/" + NTFY
    app = "https://" + "aksss4589.github.io/football-3bet-bot/"
    requests.post(u, data=msg.encode("utf-8"), headers={"Title": title.encode("utf-8"), "Priority": priority, "Click": app})

def get_bankroll():
    r = requests.get(SB_URL + "/rest/v1/bankroll_state?id=eq.1", headers=SB_HEADERS).json()
    return r[0] if r else {"current_balance": 5000, "unit_ratio": 0.5}

def team_form_stats(team_id):
    time.sleep(6.5) # Respects football-data.org 10 req/min free limit
    u = "https://" + "api.football-data.org/v4/teams/" + str(team_id) + "/matches?status=FINISHED&limit=10"
    res = requests.get(u, headers=FD_HEADERS).json()
    games = res.get("matches", [])
    if len(games) < 5:
        return 0.0, 0.0
    total_goals, btts_hits = 0, 0
    for g in games:
        gh = g.get("score", {}).get("fullTime", {}).get("home") or 0
        ga = g.get("score", {}).get("fullTime", {}).get("away") or 0
        total_goals += (gh + ga)
        if gh >= 1 and ga >= 1:
            btts_hits += 1
    return total_goals / len(games), (btts_hits / len(games)) * 100.0

def morning_scan():
    now_ist = datetime.now(IST)
    d1 = now_ist.strftime("%Y-%m-%d")
    d2 = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")
    fd_url = "https://" + "api.football-data.org/v4/matches?dateFrom=" + d1 + "&dateTo=" + d2
    res = requests.get(fd_url, headers=FD_HEADERS).json()
    shortlist = []
    for m in res.get("matches", []):
        if m.get("competition", {}).get("code") not in TARGET_COMPS:
            continue
        ko_utc = datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00"))
        if ko_utc < datetime.now(timezone.utc) - timedelta(minutes=20):
            continue

        h_avg, h_btts = team_form_stats(m["homeTeam"]["id"])
        a_avg, a_btts = team_form_stats(m["awayTeam"]["id"])
        comb_avg = round((h_avg + a_avg) / 2.0, 2)
        comb_btts = round((h_btts + a_btts) / 2.0, 1)

        # Strict Pre-Match Filter: Avg Goals >= 2.60/match AND Combined BTTS >= 55%
        if comb_avg < 2.60 or comb_btts < 55.0:
            continue

        fid = m["id"]
        name = m["homeTeam"]["shortName"] + " vs " + m["awayTeam"]["shortName"]
        ko_ist = ko_utc.astimezone(IST).strftime("%I:%M %p IST")
        requests.post(SB_URL + "/rest/v1/tracked_matches", headers=SB_HEADERS, json={
            "fixture_id": fid, "match_name": name,
            "league": f"{m['competition']['name']} (Avg {comb_avg}g | BTTS {comb_btts}%)",
            "kickoff_ist": ko_ist, "kickoff_utc": ko_utc.isoformat(), "status": "SCHEDULED"
        })
        shortlist.append(f"• {name} ({ko_ist}) [{comb_avg}g | {comb_btts}%]")

    notify("Today's Qualified Radar", "\n".join(shortlist[:12]) if shortlist else "No matches passed the Goal-Fest stats filter today.")

def live_watchdog():
    now_utc = datetime.now(timezone.utc)
    matches = requests.get(SB_URL + "/rest/v1/tracked_matches?status=in.(SCHEDULED,ALERTED_15,ACTIVE_BET)", headers=SB_HEADERS).json()
    if not matches:
        return
    bank = get_bankroll()
    budget = round(float(bank["current_balance"]) * float(bank["unit_ratio"]))
    for m in matches:
        fid = m["fixture_id"]
        ko = datetime.fromisoformat(m["kickoff_utc"])
        mins = (now_utc - ko).total_seconds() / 60.0
        if not ((m["status"] in ("SCHEDULED", "ALERTED_15") and 14 <= mins <= 22) or (m["status"] == "ACTIVE_BET" and 110 <= mins <= 140)):
            continue
        fx_url = "https://" + "api.football-data.org/v4/matches/" + str(fid)
        fx = requests.get(fx_url, headers=FD_HEADERS).json()
        if "status" not in fx:
            continue
        st = fx["status"]
        gh = fx.get("score", {}).get("fullTime", {}).get("home") or 0
        ga = fx.get("score", {}).get("fullTime", {}).get("away") or 0
        if m["status"] == "SCHEDULED" and 14 <= mins <= 16.5:
            if gh == 0 and ga == 0:
                requests.patch(SB_URL + "/rest/v1/tracked_matches?fixture_id=eq." + str(fid), headers=SB_HEADERS, json={"status": "ALERTED_15"})
                notify("GET READY (15' 0-0): " + m["match_name"], "Match is 0-0. Open your exchange—exact stakes arriving in 3 mins!", "high")
            else:
                requests.patch(SB_URL + "/rest/v1/tracked_matches?fixture_id=eq." + str(fid), headers=SB_HEADERS, json={"status": "SKIPPED_EARLY_GOAL"})
        elif m["status"] in ("SCHEDULED", "ALERTED_15") and 17 <= mins <= 21:
            if gh == 0 and ga == 0:
                o1, o2, o3 = 1.75, 7.80, 3.85
                rs = budget * (1 - max(0.012, ((1/o1)+(1/o2)+(1/o3) - 1) * 0.45))
                s1, s2 = round(rs / o1), round(rs / o2)
                s3 = max(0, budget - s1 - s2)
                p1, p2, p3 = round(s1*o1 - budget, 2), round(s2*o2 - budget, 2), round(s3*o3 - budget, 2)
                requests.patch(SB_URL + "/rest/v1/tracked_matches?fixture_id=eq." + str(fid), headers=SB_HEADERS, json={
                    "status": "ALERTED_18", "o1": o1, "o2": o2, "o3": o3, "s1": s1, "s2": s2, "s3": s3, "pnl1": p1, "pnl2": p2, "pnl3": p3
                })
                notify("PLACE BETS NOW — " + m["match_name"], f"1. Under 2.5: ₹{s1}\n2. BTTS No & O2.5: ₹{s2}\n3. BTTS Yes & O2.5: ₹{s3}\nTap to confirm!", "urgent")
            else:
                requests.patch(SB_URL + "/rest/v1/tracked_matches?fixture_id=eq." + str(fid), headers=SB_HEADERS, json={"status": "SKIPPED_EARLY_GOAL"})
        elif m["status"] == "ACTIVE_BET" and st == "FINISHED":
            outcome, pnl = ("SHIELD_1", float(m["pnl1"])) if (gh + ga) <= 2 else (("SHIELD_2", float(m["pnl2"])) if (gh == 0 or ga == 0) else ("SPEAR_WIN", float(m["pnl3"])))
            new_bal = round(float(bank["current_balance"]) + pnl, 2)
            requests.patch(SB_URL + "/rest/v1/bankroll_state?id=eq.1", headers=SB_HEADERS, json={"current_balance": new_bal})
            requests.patch(SB_URL + "/rest/v1/tracked_matches?fixture_id=eq." + str(fid), headers=SB_HEADERS, json={"status": "SETTLED", "final_score": f"{gh}-{ga}", "settlement_outcome": outcome, "realized_pnl": pnl})
            notify(f"SETTLED: {m['match_name']} ({gh}-{ga})", f"Result: {outcome} ({'+' if pnl>=0 else ''}₹{pnl})\nNew Balance: ₹{new_bal}", "high")

if __name__ == "__main__":
    morning_scan() if os.environ.get("RUN_MODE", "live") == "morning" else live_watchdog()
