import argparse
import json
import os
from pathlib import Path
import boto3

REGION = "ap-northeast-2"
WEB_ACL_NAME = "linkticket-dev-waf"
WEB_ACL_ID = "49cdf403-c15e-4f83-9d77-a0bd8df64aac"
IP_SET_ARN = "arn:aws:wafv2:ap-northeast-2:797260139437:regional/ipset/linkticket-dev-soar-blocklist/953467c4-19cc-4390-b1a7-44bbc8ec5411"
RULE_NAME = "SOARBlocklist"

parser = argparse.ArgumentParser(description="Safely attach/detach the SOAR IP set rule to the existing regional Web ACL.")
group = parser.add_mutually_exclusive_group()
group.add_argument("--apply", action="store_true", help="Apply the Web ACL rule change to AWS.")
group.add_argument("--rollback", action="store_true", help="Remove only the SOARBlocklist rule from the Web ACL.")
args = parser.parse_args()

profile = os.environ.get("AWS_PROFILE", "linkticket-d")
session = boto3.Session(profile_name=profile, region_name=REGION)
waf = session.client("wafv2")
response = waf.get_web_acl(Name=WEB_ACL_NAME, Id=WEB_ACL_ID, Scope="REGIONAL")
web_acl = response["WebACL"]
rules = list(web_acl.get("Rules", []))
existing = next((r for r in rules if r.get("Name") == RULE_NAME), None)

if args.rollback:
    if existing is None:
        print("SOARBlocklist is already absent; nothing to change.")
        raise SystemExit(0)
    new_rules = [r for r in rules if r.get("Name") != RULE_NAME]
    operation = "REMOVE SOARBlocklist rule"
else:
    expected_rule = {
        "Name": RULE_NAME,
        "Priority": 5,
        "Statement": {"IPSetReferenceStatement": {"ARN": IP_SET_ARN}},
        "Action": {"Block": {}},
        "VisibilityConfig": {
            "SampledRequestsEnabled": True,
            "CloudWatchMetricsEnabled": True,
            "MetricName": "linkticket-soar-blocklist",
        },
    }
    if existing is not None:
        if existing.get("Statement") != expected_rule["Statement"] or existing.get("Action") != expected_rule["Action"]:
            raise SystemExit("A different SOARBlocklist rule already exists; refusing to overwrite it.")
        print("SOARBlocklist rule already exists and references the expected IP set.")
        raise SystemExit(0)
    if any(r.get("Priority") == 5 for r in rules):
        raise SystemExit("Priority 5 is already occupied; refusing to alter existing rules.")
    new_rules = sorted(rules + [expected_rule], key=lambda r: r["Priority"])
    operation = "ADD SOARBlocklist rule at priority 5"

allowed = (
    "Description", "CustomResponseBodies", "CaptchaConfig", "ChallengeConfig",
    "TokenDomains", "AssociationConfig", "DataProtectionConfig",
    "OnSourceDDoSProtectionConfig", "ApplicationConfig",
)
request = {
    "Name": web_acl["Name"],
    "Id": WEB_ACL_ID,
    "Scope": "REGIONAL",
    "DefaultAction": web_acl["DefaultAction"],
    "Rules": new_rules,
    "VisibilityConfig": web_acl["VisibilityConfig"],
    "LockToken": response["LockToken"],
}
for key in allowed:
    if key in web_acl:
        request[key] = web_acl[key]

preview = {k: v for k, v in request.items() if k != "LockToken"}
Path("soar-web-acl-update-preview.json").write_text(json.dumps(preview, indent=2, default=lambda value: value.decode("utf-8") if isinstance(value, bytes) else str(value)), encoding="utf-8")
print(f"Prepared: {operation}")
print("Preview saved: soar-web-acl-update-preview.json")
print(f"Existing rules preserved: {len(rules)} -> {len(new_rules)}")
if not args.apply and not args.rollback:
    print("PREVIEW ONLY. No AWS changes were made. Add --apply to add the rule, or --rollback to remove it.")
    raise SystemExit(0)

result = waf.update_web_acl(**request)
print("WEB_ACL_UPDATE_SUBMITTED")
print("WebACL ARN:", result.get("Summary", {}).get("ARN", web_acl.get("ARN")))
print("The SOAR IP set is currently empty; adding this rule alone does not block any IP.")
