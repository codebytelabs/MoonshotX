import json
import asyncio
import os
import logging
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("moonshotx.chiron")

CHIRON_MIN_CONFIRMATIONS = int(os.environ.get("CHIRON_MIN_CONFIRMATIONS", 3))

async def run_chiron(db):
    """
    1. Reads self_improver proposals from mongo collection `self_improvement_reviews`.
    2. Promotes any proposal observed N >= CHIRON_MIN_CONFIRMATIONS times.
    3. Writes to config/chiron_promotions.json.
    """
    logger.info("[Chiron] Running self-improvement proposal evaluation...")
    
    # 1. Fetch recent reviews
    cursor = db.self_improvement_reviews.find({}).sort("created_at", -1).limit(50)
    docs = []
    async for doc in cursor:
        docs.append(doc)
        
    if not docs:
        logger.info("[Chiron] No self-improvement reviews found.")
        return
        
    proposal_counts = {}
    for doc in docs:
        proposals = doc.get("proposals", [])
        for prop in proposals:
            if isinstance(prop, str):
                prop_key = prop
            elif isinstance(prop, dict):
                prop_key = json.dumps(prop, sort_keys=True)
            else:
                continue
                
            proposal_counts[prop_key] = proposal_counts.get(prop_key, 0) + 1
            
    promotions = []
    for prop_key, count in proposal_counts.items():
        if count >= CHIRON_MIN_CONFIRMATIONS:
            promotions.append({"proposal": prop_key, "confirmations": count})
            
    if promotions:
        out_path = Path("config/chiron_promotions.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        
        current_promotions = {}
        if out_path.exists():
            try:
                current_promotions = json.loads(out_path.read_text())
            except Exception:
                pass
                
        current_promotions["promotions"] = current_promotions.get("promotions", [])
        
        # Merge new promotions
        for p in promotions:
            if not any(x.get("proposal") == p["proposal"] for x in current_promotions["promotions"]):
                current_promotions["promotions"].append(p)
                
        current_promotions["updated_at"] = datetime.now(timezone.utc).isoformat()
        
        out_path.write_text(json.dumps(current_promotions, indent=2))
        logger.info(f"[Chiron] Promoted {len(promotions)} new proposals.")
    else:
        logger.info("[Chiron] No proposals met the confirmation threshold.")
