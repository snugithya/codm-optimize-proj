import csv
import json
import os
import subprocess
import sys

HISTORY_FILE = "history.json"


def summarize_csv(path):
    temps, volts, watts = [], [], []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            temps.append(float(r["temp_c"]))
            volts.append(int(r["voltage_mv"]))
            watts.append(float(r["power_w"]))
    if not temps:
        raise ValueError(f"{path} has no telemetry rows yet.")
    return {
        "samples": len(temps),
        "start_temp_c": temps[0],
        "peak_temp_c": max(temps),
        "min_voltage_mv": min(volts),
        "avg_power_w": round(sum(watts) / len(watts), 3),
        "peak_power_w": max(watts),
    }


def main():
    if len(sys.argv) < 3:
        print('Usage: python pack.py telemetry_baseline.csv "short note on FPS/stutter/setup"')
        sys.exit(1)

    csv_path, user_note = sys.argv[1], sys.argv[2]
    stats = summarize_csv(csv_path)

    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            history = json.load(f)
    else:
        history = []

    history.append({"file": csv_path, "note": user_note, "stats": stats})
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)

    prompt = (
        "You are an empirical systems engineer optimizing mobile performance on an iPhone 13 (77% battery health).\n"
        "Here is the full measured experiment history so far (real USB telemetry, NOT estimates):\n"
        f"{json.dumps(history, indent=2)}\n\n"
        "Rules:\n"
        "1. Verdict: Did the latest run measurably beat the best previous run? (PASS or REJECT)\n"
        "2. Root cause: Point strictly to what changed in temperature, voltage sag (min_voltage_mv), or power_w.\n"
        "3. Next experiment: Propose EXACTLY ONE isolated variable to test next, and state the exact measurable "
        "threshold that will prove or disprove it. No multi-variable overhauls.\n"
    )

    with open("latest_prompt.txt", "w", encoding="utf-8") as f:
        f.write(prompt)

    subprocess.run(["clip"], input=prompt, text=True, check=True)
    print(f"Updated {HISTORY_FILE} and copied prompt to clipboard (also saved to latest_prompt.txt).")


if __name__ == "__main__":
    main()