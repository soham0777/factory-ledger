"""One command to run the prototype locally.

    python run.py               # start on http://127.0.0.1:8000 (seeds the DB on first start)
    python run.py --reset       # wipe and reload the Section 5 master data
    python run.py --benchmark   # wipe, reload, play the whole Section 5 scenario, then start
"""
import argparse
import os

from factory_ledger import create_app

ap = argparse.ArgumentParser()
ap.add_argument("--reset", action="store_true")
ap.add_argument("--benchmark", action="store_true")
ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
args = ap.parse_args()

db_path = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance", "factory.db")
os.makedirs(os.path.dirname(db_path), exist_ok=True)
if args.reset or args.benchmark:
    from factory_ledger.seed import fresh_db
    db = fresh_db(db_path)
    if args.benchmark:
        from factory_ledger.benchmark import run_scenario
        run_scenario(db)
        print("Section 5 scenario loaded.")
    db.close()

app = create_app(db_path)
print(f"Open http://{args.host}:{args.port}  (logins: admin, salesman_a, salesman_b, production, auditor, owner / demo123)")
app.run(host=args.host, port=args.port, debug=False, threaded=False)
