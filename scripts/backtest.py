import argparse
import sys

def main():
    parser = argparse.ArgumentParser(description="Run strategy backtest.")
    parser.add_argument("--strategy", required=True, help="Strategy name to backtest")
    parser.add_argument("--period", required=True, help="Time period, e.g. 2025-01-01:2026-01-01")
    args = parser.parse_args()
    print(f"Running backtest for {args.strategy} over {args.period}...")

if __name__ == "__main__":
    main()
