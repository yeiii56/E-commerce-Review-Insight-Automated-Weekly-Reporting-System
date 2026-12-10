import sqlite3

path = r"c:/Users/33368/CodeBuddy/20261012135054/chm_sentiment/data/chm.db"
con = sqlite3.connect(path)
con.row_factory = sqlite3.Row

print("--- aspects ---")
for r in con.execute("SELECT * FROM aspects ORDER BY sort_order"):
    print(tuple(r))

print("--- reviews informative ---")
for r in con.execute("SELECT is_informative, COUNT(*) FROM reviews GROUP BY is_informative"):
    print(tuple(r))

print("--- mentions: sentiment x actionable ---")
for r in con.execute(
    "SELECT sentiment, actionable, COUNT(*) FROM aspect_mentions GROUP BY sentiment, actionable"
):
    print(tuple(r))

print("--- mentions: aspect x actionable ---")
for r in con.execute(
    "SELECT aspect, SUM(actionable), COUNT(*) FROM aspect_mentions GROUP BY aspect ORDER BY aspect"
):
    print(tuple(r))

print("--- mentions per aspect sentiment ---")
for r in con.execute(
    "SELECT aspect, sentiment, COUNT(*) c FROM aspect_mentions GROUP BY aspect, sentiment ORDER BY aspect, sentiment"
):
    print(tuple(r))

print("--- severity distribution ---")
for r in con.execute("SELECT severity, COUNT(*) FROM aspect_mentions GROUP BY severity ORDER BY severity"):
    print(tuple(r))

print("--- flags used ---")
for r in con.execute("SELECT flags, COUNT(*) FROM reviews GROUP BY flags ORDER BY 2 DESC LIMIT 10"):
    print(tuple(r))

print("--- rating x sentiment ---")
for r in con.execute("SELECT rating, sentiment, COUNT(*) FROM reviews GROUP BY rating, sentiment ORDER BY rating"):
    print(tuple(r))

print("--- review id 1 recompute inputs ---")
r = con.execute("SELECT * FROM reviews WHERE id = 1").fetchone()
print(dict(r))
con.close()
