import json
import ast

transcript_path = "/Users/vishnuvardhanmedara/.gemini/antigravity-ide/brain/85af5f5e-0ba1-4af3-85f9-e887d5adcf29/.system_generated/logs/transcript.jsonl"

with open(transcript_path, "r") as f:
    for line in f:
        try:
            entry = json.loads(line)
            if entry.get("type") == "PLANNER_RESPONSE":
                tool_calls = entry.get("tool_calls", [])
                for tc in tool_calls:
                    if "write_to_file" in tc.get("name", ""):
                        args = tc.get("args", {})
                        # In the log format, the args values are often JSON-escaped strings
                        target_file_raw = args.get("TargetFile", "")
                        try:
                            target_file = json.loads(target_file_raw)
                        except:
                            target_file = target_file_raw.strip('"\'')
                        
                        if "__tests__/test_swarm_advice_validation.py" in target_file:
                            content_raw = args.get("CodeContent", "")
                            try:
                                content = json.loads(content_raw)
                            except:
                                content = content_raw.strip('"\'')
                                try:
                                    content = content.encode('utf-8').decode('unicode_escape')
                                except:
                                    pass
                            with open(target_file, "w") as out:
                                out.write(content)
                            print(f"Restored {target_file}")
        except Exception as e:
            pass
