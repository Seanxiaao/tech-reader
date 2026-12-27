"""CDK entry point. Settings that say who or where you are come from infra/.env, never from git."""
import os

import aws_cdk as cdk

from account_stack import AccountStack
from stack import ReaderStack

app = cdk.App()
# The legacy synthesizer deploys with the caller's own login: no bootstrap bucket or extra admin roles.
common = {"env": cdk.Environment(region="us-west-2"), "termination_protection": True}
ReaderStack(app, "TechReader", synthesizer=cdk.LegacyStackSynthesizer(), **common)
# Only on Ye's Mac, where infra/.env holds the address; GitHub neither has it nor needs it.
if email := os.environ.get("BUDGET_EMAIL"):
    AccountStack(app, "TechReaderAccount", budget_email=email, app_stack="TechReader",
                 synthesizer=cdk.LegacyStackSynthesizer(), **common)
app.synth()
