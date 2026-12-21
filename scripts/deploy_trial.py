"""Publish a tested GitHub build to the existing CSMind trial stack."""
import hashlib
import os
from pathlib import Path
from urllib.request import urlopen

import boto3
from botocore.exceptions import ClientError

STACK = "csmind-hybrid"
REGION = "ap-southeast-2"
BUCKET = "csmind-trial-artifacts-620176731280-ap-southeast-2"
ARTIFACTS = (".build/hybrid-api.zip", ".build/hybrid-workers.zip",
             ".build/hybrid-minilm.zip", "stepfunctions/hybrid_research.json")
DELIVERY_STACK = "csmind-github-delivery"
ROLE_OUTPUT = "StackServiceRoleArn"


def service_role(formation):
    """CloudFormation service role that performs the update (infrastructure/github-deploy.yaml)."""
    if arn := os.environ.get("CSMIND_STACK_ROLE_ARN"):
        return arn
    outputs = formation.describe_stacks(StackName=DELIVERY_STACK)["Stacks"][0].get("Outputs", [])
    for output in outputs:
        if output["OutputKey"] == ROLE_OUTPUT:
            return output["OutputValue"]
    raise RuntimeError(f"{DELIVERY_STACK} has no {ROLE_OUTPUT} output; set CSMIND_STACK_ROLE_ARN")


def publish():
    s3 = boto3.client("s3", region_name=REGION)
    formation = boto3.client("cloudformation", region_name=REGION)
    stack = formation.describe_stacks(StackName=STACK)["Stacks"][0]
    role_arn = service_role(formation)
    template = Path("hybrid.yaml").read_text(encoding="utf-8")
    for filename in ARTIFACTS:
        path = Path(filename)
        field = "CodeUri" if path.suffix == ".zip" else "DefinitionUri"
        reference = f"{field}: {filename}"
        if sum(line.strip() == reference for line in template.splitlines()) != 1:
            raise ValueError(f"Expected one {reference} in hybrid.yaml")
        with path.open("rb") as body:
            digest = hashlib.file_digest(body, "sha256").hexdigest()
            key = f"ci/{digest}/{path.name}"
            body.seek(0)
            s3.put_object(Bucket=BUCKET, Key=key, Body=body)
        template = template.replace(reference, f"{field}: s3://{BUCKET}/{key}")

    try:
        formation.update_stack(
            StackName=STACK, TemplateBody=template, RoleARN=role_arn,
            Parameters=[{"ParameterKey": p["ParameterKey"], "UsePreviousValue": True}
                        for p in stack["Parameters"]],
            Capabilities=["CAPABILITY_IAM", "CAPABILITY_AUTO_EXPAND"],
            ClientRequestToken=f"github-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}",
        )
    except ClientError as error:
        if error.response["Error"]["Message"] != "No updates are to be performed.":
            raise
    else:
        formation.get_waiter("stack_update_complete").wait(
            StackName=STACK, WaiterConfig={"Delay": 10, "MaxAttempts": 180})
    outputs = formation.describe_stacks(StackName=STACK)["Stacks"][0]["Outputs"]
    endpoint = next(o["OutputValue"] for o in outputs if o["OutputKey"] == "Endpoint")
    with urlopen(endpoint.rstrip("/") + "/", timeout=30) as response:
        if response.status != 200 or b"CSMind" not in response.read():
            raise RuntimeError("The workspace smoke test failed")
    print(f"Verified {os.environ['GITHUB_SHA']} at {endpoint}")


if __name__ == "__main__":
    publish()
