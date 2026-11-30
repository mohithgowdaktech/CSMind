import json
import os

from app.services.aws import client, save_report
from app.sources import live
from lambdas.workflow import digest, put


def handler(event, context):
    function = event["function"]
    params = {p["name"]: p["value"] for p in event.get("parameters", [])}
    if function == "live_search":
        papers, unavailable = live(params["query"][:180])
        for paper in papers:
            put("S3_REPORTS_BUCKET", f"citations/{digest(paper['id'])}.json", json.dumps(paper))
        body = {"papers": [{**p, "summary": p["summary"][:600]} for p in papers[:10]],
                "unavailable": unavailable}
    elif function == "save_draft":
        text = params["markdown"][:20000]
        draft = digest(event["sessionId"] + text)
        key = f"drafts/{draft}.md"
        save_report(key, text)
        client("dynamodb").put_item(TableName=os.environ["DYNAMO_REPORTS_TABLE"],
            Item={"report_id": {"S": "draft-" + draft}, "report_key": {"S": key}})
        body = {"saved": True, "draft": draft}
    else:
        raise ValueError("Unknown agent action")
    return {"messageVersion": "1.0", "response": {"actionGroup": event["actionGroup"],
            "function": function, "functionResponse": {"responseBody": {"TEXT": {"body": json.dumps(body, ensure_ascii=False)}}}}}
