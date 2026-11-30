"""Submit a research job to the deployed Cognito-protected API and display its result."""
import argparse
import json
import os
import time
from getpass import getpass
from urllib.request import Request, urlopen

import boto3


def id_token(identity, app_client):
    username = input("Cognito email: ").strip()
    login = identity.initiate_auth(ClientId=app_client, AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": username, "PASSWORD": getpass("Cognito password: ")})
    if login.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
        login = identity.respond_to_auth_challenge(ClientId=app_client, Session=login["Session"],
            ChallengeName="NEW_PASSWORD_REQUIRED",
            ChallengeResponses={"USERNAME": username, "NEW_PASSWORD": getpass("Choose a permanent password: ")})
    if "AuthenticationResult" not in login:
        raise RuntimeError("Complete the account login challenge and set CSMIND_ID_TOKEN to an ID token.")
    return login["AuthenticationResult"]["IdToken"]


def api(url, token, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = Request(url, data=body, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", default="How do efficient transformers reduce attention memory?")
    parser.add_argument("--stack", default="csmind-hybrid")
    args = parser.parse_args()
    session = boto3.Session(region_name="ap-southeast-2")
    stack = session.client("cloudformation").describe_stacks(StackName=args.stack)["Stacks"][0]
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack["Outputs"]}
    token = os.getenv("CSMIND_ID_TOKEN") or id_token(session.client("cognito-idp"), outputs["ClientId"])
    job = api(outputs["Endpoint"] + "/jobs", token, {"topic": args.question})
    url = outputs["Endpoint"] + job["status_url"]
    print("Job", job["job_id"], flush=True)
    deadline = time.monotonic() + 1260
    while time.monotonic() < deadline:
        result = api(url, token)
        if result["status"] in ("ready", "review_required"):
            for i, review in enumerate(result["reviews"], 1):
                print(f"Attempt {i}: {review['score']:.2f} — {review['reason']}")
            print(result["status"], result["answer"], sep="\n\n")
            print("Usage by model call:", json.dumps(result["usage"]))
            print("Evidence in S3:", result["audit_key"])
            return
        if result["status"] != "RUNNING":
            raise RuntimeError(f"Execution {result['status']}. Inspect its Step Functions history.")
        time.sleep(5)
    raise TimeoutError(f"Polling timed out. Resume with GET {url} and the same user's ID token.")


if __name__ == "__main__":
    main()
