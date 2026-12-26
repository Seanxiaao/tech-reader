"""CDK entry point. Settings that say who or where you are come from infra/.env, never from git."""
import os

import aws_cdk as cdk

from stack import ReaderStack

email = os.environ.get("BUDGET_EMAIL", "")
if "@" not in email:
    raise SystemExit("Set BUDGET_EMAIL in infra/.env (copy infra/.env.example)")

app = cdk.App()
# The legacy synthesizer deploys with your own login: no bootstrap bucket or extra admin roles.
ReaderStack(app, "TechReader", budget_email=email, env=cdk.Environment(region="us-west-2"),
            synthesizer=cdk.LegacyStackSynthesizer(), termination_protection=True)
app.synth()
