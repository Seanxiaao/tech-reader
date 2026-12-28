"""The server and what it needs. No account ids, addresses or names of people belong in this file:
the repository is public. See docs/DESIGN-M1-DEPLOY.md."""
from aws_cdk import CfnOutput, Duration, RemovalPolicy, Size, Stack, Tags
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_dlm as dlm
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from constructs import Construct

# Ubuntu 24.04 arm64 in us-west-2, from cloud-images.ubuntu.com/locator/ec2. Pinned on purpose:
# a new image replaces the server on the next deploy. Updates install themselves instead.
UBUNTU_AMI = "ami-01b116f65cddaed67"
NAME = "tech-reader"
# Both made by account_stack.py.
MONITORING_POLICY = "tech-reader-monitoring"
ALERTS_TOPIC = "tech-reader-alerts"


class ReaderStack(Stack):
    def __init__(self, scope: Construct, id: str, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)

        vpc = ec2.Vpc(self, "Vpc", max_azs=1, nat_gateways=0, subnet_configuration=[
            ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24)])
        subnet = vpc.public_subnets[0]

        # Nothing may connect in. Tailscale and SSM both connect outwards.
        firewall = ec2.SecurityGroup(self, "Firewall", vpc=vpc, allow_all_outbound=True,
                                     description="No inbound traffic")

        role = iam.Role(self, "ServerRole", assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
                        managed_policies=[
                            iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore"),
                            iam.ManagedPolicy.from_managed_policy_name(self, "Monitoring", MONITORING_POLICY)])

        data = ec2.Volume(self, "Data", availability_zone=subnet.availability_zone, size=Size.gibibytes(10),
                          volume_type=ec2.EbsDeviceVolumeType.GP3, encrypted=True, removal_policy=RemovalPolicy.RETAIN)
        Tags.of(data).add("Name", f"{NAME}-data")
        Tags.of(data).add("Backup", NAME)

        # No first-boot script: deploy.sh sets the server up, and keeps it that way.
        server = ec2.Instance(
            self, "Server", vpc=vpc, vpc_subnets=ec2.SubnetSelection(subnets=[subnet]),
            instance_type=ec2.InstanceType("t4g.micro"),
            machine_image=ec2.MachineImage.generic_linux({"us-west-2": UBUNTU_AMI}),
            # Containers are one network hop further away than the server itself, so an imported page
            # can never lead to its AWS credentials.
            http_tokens=ec2.HttpTokens.REQUIRED, http_put_response_hop_limit=1,
            security_group=firewall, role=role, associate_public_ip_address=True,
            block_devices=[ec2.BlockDevice(device_name="/dev/sda1", volume=ec2.BlockDeviceVolume.ebs(
                8, volume_type=ec2.EbsDeviceVolumeType.GP3, encrypted=True))])
        Tags.of(server).add("Name", NAME)
        # Without credits a busy t4g is slowed down; with "unlimited", the default, it costs extra.
        server.instance.credit_specification = ec2.CfnInstance.CreditSpecificationProperty(cpu_credits="standard")

        ec2.CfnVolumeAttachment(self, "DataAttachment", device="/dev/sdf", instance_id=server.instance_id,
                                volume_id=data.volume_id)

        backup_role = iam.Role(self, "BackupRole", assumed_by=iam.ServicePrincipal("dlm.amazonaws.com"),
                               managed_policies=[iam.ManagedPolicy.from_aws_managed_policy_name(
                                   "service-role/AWSDataLifecycleManagerServiceRole")])
        policy = dlm.CfnLifecyclePolicy
        policy(self, "DailyBackup", description="Daily snapshots of the reader data", state="ENABLED",
               execution_role_arn=backup_role.role_arn,
               policy_details=policy.PolicyDetailsProperty(
                   resource_types=["VOLUME"], target_tags=[{"key": "Backup", "value": NAME}],
                   schedules=[policy.ScheduleProperty(
                       name="daily", copy_tags=True,
                       create_rule=policy.CreateRuleProperty(interval=24, interval_unit="HOURS", times=["10:00"]),
                       retain_rule=policy.RetainRuleProperty(count=14))]))

        # ---------- alarms, by email ----------
        # 10 alarms and 10 custom metrics are free. server_watch.py sends the two TechReader metrics.
        topic = f"arn:{self.partition}:sns:{self.region}:{self.account}:{ALERTS_TOPIC}"

        def alarm(name: str, what: str, metric: str, threshold: float, periods: int, *, below: bool = False,
                  missing: str = "notBreaching", namespace: str = "TechReader", server_id: str = "") -> None:
            cloudwatch.CfnAlarm(
                self, name, alarm_name=f"{NAME}-{name.lower()}", alarm_description=what,
                namespace=namespace, metric_name=metric, statistic="Minimum" if below else "Maximum",
                dimensions=[{"name": "InstanceId", "value": server_id}] if server_id else None,
                period=int(Duration.minutes(5).to_seconds()), evaluation_periods=periods, threshold=threshold,
                comparison_operator="LessThanThreshold" if below else "GreaterThanOrEqualToThreshold",
                treat_missing_data=missing, alarm_actions=[topic], ok_actions=[topic])

        alarm("Down", "The reader has not answered for 15 minutes, or the server sends nothing.",
              "Healthy", 1, 3, below=True, missing="breaching")
        alarm("Disk", "A disk of the server is 85% full.", "DiskUsed", 85, 3)
        alarm("Machine", "AWS finds a fault in the server itself.", "StatusCheckFailed", 1, 2,
              namespace="AWS/EC2", server_id=server.instance_id)

        CfnOutput(self, "InstanceId", value=server.instance_id)
