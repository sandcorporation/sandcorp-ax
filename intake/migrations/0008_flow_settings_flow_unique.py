from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("intake", "0007_flow_settings_per_flow")]

    operations = [
        migrations.AddConstraint(
            model_name="flowsettings",
            constraint=models.UniqueConstraint(
                fields=("tenant", "flow"), name="intake_flow_settings_flow"
            ),
        ),
    ]
