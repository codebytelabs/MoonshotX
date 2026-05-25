import sys

def main():
    print("Running nightly postmortem swarm...")
    # Runs postmortem_us swarm against last 24h of closed trades
    # Saves results to mongo + FTS5

if __name__ == "__main__":
    main()
