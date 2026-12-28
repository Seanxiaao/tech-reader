"""Set up once, from Ye's Mac: who may deploy, the budget alert, and where logs and alarms go. Everything else is deployed by
GitHub Actions, which cannot change this stack, so it cannot widen its own permissions."""
from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from constructs import Construct

from stack import ALERTS_TOPIC, MONITORING_POLICY, NAME

# The "production" environment of this repository, which only runs what Ye has approved. The numbers
# are GitHub's public, permanent ids: a new account or repository with the same name does not match.
GITHUB_SUBJECT = "repo:Seanxiaao@18409250/tech-reader@1511910800:environment:production"
GITHUB_ISSUER = "token.actions.githubusercontent.com"
DEPLOY_ROLE = "tech-reader-deploy"                          # taken by GitHub Actions
CREATE_ROLE = "tech-reader-cloudformation"                  # taken by CloudFormation on its behalf


class AccountStack(Stack):
    def __init__(self, scope: Construct, id: str, *, budget_email: str, app_stack: str, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)

        def arn(service: str, resource: str, *, region: str = "", account: str | None = None) -> str:
            account = self.account if account is None else account
            return f"arn:{self.partition}:{service}:{region}:{account}:{resource}"

        def allow(role: iam.Role, actions: list[str], resources: list[str], conditions: dict | None = None,
                  effect: iam.Effect = iam.Effect.ALLOW) -> None:
            role.add_to_policy(iam.PolicyStatement(effect=effect, actions=actions, resources=resources,
                                                   conditions=conditions or {}))

        # ---------- what CloudFormation may create ----------
        create = iam.Role(self, "CreateRole", role_name=CREATE_ROLE,
                          assumed_by=iam.ServicePrincipal("cloudformation.amazonaws.com"))
        here = {"StringEquals": {"aws:RequestedRegion": self.region}}
        allow(create, ["ec2:*", "dlm:*"], ["*"], here)
        allow(create, ["ec2:RunInstances"], [arn("ec2", "instance/*", region="*")],
              {"StringNotLike": {"ec2:InstanceType": "t4g.*"}}, iam.Effect.DENY)          # nothing expensive
        # Roles of the app stack only, and only with the policies it uses.
        names = [arn("iam", f"role/{app_stack}-*"), arn("iam", f"instance-profile/{app_stack}-*")]
        allow(create, ["iam:CreateRole", "iam:DeleteRole", "iam:GetRole", "iam:TagRole", "iam:UntagRole",
                       "iam:UpdateAssumeRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies",
                       "iam:CreateInstanceProfile", "iam:DeleteInstanceProfile", "iam:GetInstanceProfile",
                       "iam:TagInstanceProfile", "iam:UntagInstanceProfile",
                       "iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile"], names)
        allow(create, ["iam:AttachRolePolicy", "iam:DetachRolePolicy"], names[:1], {"ArnEquals": {"iam:PolicyARN": [
            arn("iam", "policy/AmazonSSMManagedInstanceCore", account="aws"),
            arn("iam", "policy/service-role/AWSDataLifecycleManagerServiceRole", account="aws"),
            arn("iam", f"policy/{MONITORING_POLICY}")]}})
        allow(create, ["cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms", "cloudwatch:DescribeAlarms",
                       "cloudwatch:ListTagsForResource", "cloudwatch:TagResource", "cloudwatch:UntagResource"],
              [arn("cloudwatch", f"alarm:{NAME}-*", region=self.region)])
        allow(create, ["iam:PassRole"], names[:1],
              {"StringEquals": {"iam:PassedToService": ["ec2.amazonaws.com", "dlm.amazonaws.com"]}})

        # ---------- what GitHub Actions may do ----------
        github = iam.CfnOIDCProvider(self, "GitHub", url=f"https://{GITHUB_ISSUER}",
                                     client_id_list=["sts.amazonaws.com"])
        deploy = iam.Role(self, "DeployRole", role_name=DEPLOY_ROLE, assumed_by=iam.FederatedPrincipal(
            github.attr_arn, {"StringEquals": {f"{GITHUB_ISSUER}:aud": "sts.amazonaws.com",
                                               f"{GITHUB_ISSUER}:sub": GITHUB_SUBJECT}},
            "sts:AssumeRoleWithWebIdentity"))
        stack = [arn("cloudformation", f"stack/{app_stack}/*", region=self.region)]
        allow(deploy, ["cloudformation:CreateChangeSet", "cloudformation:DeleteChangeSet",
                       "cloudformation:ExecuteChangeSet", "cloudformation:Describe*", "cloudformation:Get*",
                       "cloudformation:List*", "cloudformation:RollbackStack",
                       "cloudformation:ContinueUpdateRollback", "cloudformation:TagResource",
                       "cloudformation:UpdateTerminationProtection"], stack)
        # A first deploy that fails leaves an empty stack that can only be deleted; the data disk is kept.
        allow(deploy, ["cloudformation:DeleteStack"], stack)
        allow(deploy, ["cloudformation:DescribeStacks", "cloudformation:DescribeEvents",
                       "cloudformation:ValidateTemplate", "cloudformation:GetTemplateSummary",
                       "ec2:DescribeInstances", "ssm:DescribeInstanceInformation", "ssm:GetCommandInvocation"], ["*"])
        allow(deploy, ["iam:PassRole"], [create.role_arn],
              {"StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}})
        allow(deploy, ["ssm:SendCommand"],
              [arn("ssm", "document/AWS-RunShellScript", region=self.region, account="")])
        allow(deploy, ["ssm:SendCommand"], [arn("ec2", "instance/*", region=self.region)],
              {"StringEquals": {"ssm:resourceTag/Name": "tech-reader"}})

        # ---------- budget ----------
        def warn(kind: str, percent: int) -> budgets.CfnBudget.NotificationWithSubscribersProperty:
            return budgets.CfnBudget.NotificationWithSubscribersProperty(
                notification=budgets.CfnBudget.NotificationProperty(
                    comparison_operator="GREATER_THAN", notification_type=kind, threshold=percent,
                    threshold_type="PERCENTAGE"),
                subscribers=[budgets.CfnBudget.SubscriberProperty(address=budget_email, subscription_type="EMAIL")])

        budgets.CfnBudget(self, "Budget", budget=budgets.CfnBudget.BudgetDataProperty(
            budget_type="COST", time_unit="MONTHLY",
            budget_limit=budgets.CfnBudget.SpendProperty(amount=15, unit="USD")),
            notifications_with_subscribers=[warn("ACTUAL", 80), warn("FORECASTED", 100)])

        # ---------- logs and alarms ----------
        # server_watch.py deletes logs after 21 days; CloudWatch has no such choice. 30 is for when it does not run.
        group = logs.LogGroup(self, "Logs", log_group_name=f"/{NAME}", retention=logs.RetentionDays.ONE_MONTH,
                              removal_policy=RemovalPolicy.DESTROY)
        # AWS sends a link to this address; alarms arrive once it has been opened.
        sns.CfnTopic(self, "Alerts", topic_name=ALERTS_TOPIC, subscription=[
            sns.CfnTopic.SubscriptionProperty(endpoint=budget_email, protocol="email")])
        # For the server. Kept here, so that a release cannot give the server more.
        iam.ManagedPolicy(self, "Monitoring", managed_policy_name=MONITORING_POLICY, statements=[
            iam.PolicyStatement(actions=["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams",
                                         "logs:DeleteLogStream"],
                                resources=[group.log_group_arn, arn("logs", f"log-group:/{NAME}:log-stream:*", region=self.region)]),
            iam.PolicyStatement(actions=["cloudwatch:PutMetricData"], resources=["*"],
                                conditions={"StringEquals": {"cloudwatch:namespace": "TechReader"}})])
