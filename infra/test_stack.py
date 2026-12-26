"""What must stay true of the server. Runs without an AWS account."""
import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from stack import ReaderStack


@pytest.fixture(scope="module")
def template():
    app = cdk.App()
    return Template.from_stack(ReaderStack(app, "T", budget_email="someone@example.com",
                                           env=cdk.Environment(region="us-west-2"),
                                           synthesizer=cdk.LegacyStackSynthesizer()))


def test_nothing_can_connect_in(template):
    template.resource_count_is("AWS::EC2::SecurityGroupIngress", 0)
    for group in template.find_resources("AWS::EC2::SecurityGroup").values():
        assert "SecurityGroupIngress" not in group["Properties"]
    assert "KeyName" not in json.dumps(template.to_json())


def test_containers_cannot_reach_the_servers_credentials(template):
    assert '"HttpPutResponseHopLimit": 1' in json.dumps(template.to_json())
    assert '"HttpTokens": "required"' in json.dumps(template.to_json())


def test_server_may_only_use_ssm(template):
    template.resource_count_is("AWS::IAM::Policy", 0)
    roles = json.dumps(template.find_resources("AWS::IAM::Role"))
    assert roles.count(":iam::aws:policy/") == 2 and "AmazonSSMManagedInstanceCore" in roles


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
    template.has_resource_properties("AWS::Budgets::Budget", {"Budget": Match.object_like({
        "BudgetLimit": {"Amount": 15, "Unit": "USD"}})})


def test_deploys_without_bootstrap(template):
    assert len(json.dumps(template.to_json())) < 50_000          # larger ones need an S3 bucket
    assert "AssetParameters" not in json.dumps(template.to_json())
