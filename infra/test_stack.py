"""What must stay true of the server. Runs without an AWS account."""
import json
import re
import subprocess
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from account_stack import AccountStack
from stack import ReaderStack


def synth(stack, **kwargs):
    return Template.from_stack(stack(cdk.App(), "T", env=cdk.Environment(region="us-west-2"),
                                     synthesizer=cdk.LegacyStackSynthesizer(), **kwargs))


@pytest.fixture(scope="module")
def template():
    return synth(ReaderStack)


@pytest.fixture(scope="module")
def account():
    return synth(AccountStack, budget_email="someone@example.com", app_stack="TechReader")


def test_nothing_can_connect_in(template):
    template.resource_count_is("AWS::EC2::SecurityGroupIngress", 0)
    for group in template.find_resources("AWS::EC2::SecurityGroup").values():
        assert "SecurityGroupIngress" not in group["Properties"]
    assert "KeyName" not in json.dumps(template.to_json())


def test_containers_cannot_reach_the_servers_credentials(template):
    assert '"HttpPutResponseHopLimit": 1' in json.dumps(template.to_json())
    assert '"HttpTokens": "required"' in json.dumps(template.to_json())


def test_server_may_only_use_ssm_and_send_its_own_logs(template):
    template.resource_count_is("AWS::IAM::Policy", 0)
    roles = json.dumps(template.find_resources("AWS::IAM::Role"))
    assert roles.count(":iam::aws:policy/") == 2 and "AmazonSSMManagedInstanceCore" in roles
    assert roles.count("policy/tech-reader-monitoring") == 1


def test_data_outlives_the_stack_and_is_backed_up(template):
    template.has_resource("AWS::EC2::Volume", {"DeletionPolicy": "Retain", "UpdateReplacePolicy": "Retain"})
    template.has_resource_properties("AWS::EC2::Volume", {
        "Encrypted": True, "Tags": Match.array_with([{"Key": "Backup", "Value": "tech-reader"}])})
    template.has_resource_properties("AWS::DLM::LifecyclePolicy", {"PolicyDetails": Match.object_like({
        "TargetTags": [{"Key": "Backup", "Value": "tech-reader"}],
        "Schedules": [Match.object_like({"RetainRule": {"Count": 14}})]})})


def test_no_costly_surprises(template):
    template.resource_count_is("AWS::EC2::NatGateway", 0)
    template.has_resource_properties("AWS::EC2::Instance", {
        "InstanceType": "t4g.micro", "CreditSpecification": {"CPUCredits": "standard"}})


def test_deploys_without_bootstrap(template):
    assert len(json.dumps(template.to_json())) < 50_000          # larger ones need an S3 bucket
    assert "AssetParameters" not in json.dumps(template.to_json())


def test_budget_alert(account):
    account.has_resource_properties("AWS::Budgets::Budget", {"Budget": Match.object_like({
        "BudgetLimit": {"Amount": 15, "Unit": "USD"}})})


def test_monitoring_is_free(template, account):
    template.resource_count_is("AWS::CloudWatch::Alarm", 3)                          # of 10
    alarms = [a["Properties"] for a in template.find_resources("AWS::CloudWatch::Alarm").values()]
    assert all(a["Period"] >= 60 and a["AlarmActions"] for a in alarms)              # shorter ones cost more
    assert len({a["MetricName"] for a in alarms if a["Namespace"] == "TechReader"}) == 2
    assert '"Monitoring": true' not in json.dumps(template.to_json())                # detailed EC2 metrics
    account.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 30})
    for kind in ("AWS::CloudWatch::Dashboard", "AWS::CloudTrail::Trail"):
        template.resource_count_is(kind, 0)


def test_a_silent_server_is_an_alarm(template):
    template.has_resource_properties("AWS::CloudWatch::Alarm", {"MetricName": "Healthy", "TreatMissingData": "breaching"})


def test_server_can_only_touch_its_own_logs(account):
    [policy] = account.find_resources("AWS::IAM::ManagedPolicy").values()
    logs, metrics = policy["Properties"]["PolicyDocument"]["Statement"]
    assert "*" not in logs["Resource"] and metrics["Action"] == "cloudwatch:PutMetricData"
    assert metrics["Condition"] == {"StringEquals": {"cloudwatch:namespace": "TechReader"}}


def test_only_the_approved_environment_may_deploy(account):
    trust = {"StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub":
            "repo:Seanxiaao@18409250/tech-reader@1511910800:environment:production"}}
    account.has_resource_properties("AWS::IAM::Role", {"RoleName": "tech-reader-deploy", "AssumeRolePolicyDocument":
        Match.object_like({"Statement": [Match.object_like({"Condition": trust})]})})


def test_deploying_cannot_widen_its_own_permissions(account):
    statements = [s for p in account.find_resources("AWS::IAM::Policy").values()
                  for s in p["Properties"]["PolicyDocument"]["Statement"] if s["Effect"] == "Allow"]
    for s in statements:
        actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
        assert "*" not in actions and "iam:*" not in actions
        assert not {"iam:PutRolePolicy", "iam:CreatePolicy", "iam:CreateUser", "iam:CreateAccessKey"} & set(actions)
        if any(a.startswith("iam:") for a in actions):
            assert s["Resource"] != "*"
        if "iam:AttachRolePolicy" in actions:
            assert len(s["Condition"]["ArnEquals"]["iam:PolicyARN"]) == 3


def test_public_logs_hide_identifiers():
    function = re.search(r"^redact\(\) \{.*?^\}", Path(__file__).with_name("common.sh").read_text(), re.S | re.M)[0]
    secret = ["123456789" + "012", "i-" + "0123456789abcdef0", "vol-" + "0123456789abcdef0", "vol" + "0123456789abcdef0", "a.b@mail.example",
              "reader.tail1234" + ".ts.net", "10.1.2.3"]
    out = subprocess.run(["bash", "-c", function + "\nredact"], input=" ".join(secret) + " aws-cdk@2 ready",
                         text=True, capture_output=True, check=True).stdout
    assert not [x for x in secret if x in out] and out.endswith("aws-cdk@2 ready")
