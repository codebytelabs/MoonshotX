import json

transcript_path = "/Users/vishnuvardhanmedara/.gemini/antigravity-ide/brain/85af5f5e-0ba1-4af3-85f9-e887d5adcf29/.system_generated/logs/transcript.jsonl"

with open(transcript_path, "r") as f:
    for line in f:
        try:
            entry = json.loads(line)
            if entry.get("type") == "PLANNER_RESPONSE":
                tool_calls = entry.get("tool_calls", [])
                for tc in tool_calls:
                    if tc.get("name") == "write_to_file":
                        args = tc.get("args", {})
                        print(args.get("TargetFile", ""))
        except Exception as e:
            pass
