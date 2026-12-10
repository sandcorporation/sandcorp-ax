from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("intake", "0011_mail_routes"),
    ]

    operations = [
        migrations.AddField(
            model_name="flowsettings",
            name="mailbox_id",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="flowsettings",
            name="mailbox_folder_id",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="flowsettings",
            name="mailbox_folder_name",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="flowsettings",
            name="mailbox_inquiry_only",
            field=models.BooleanField(default=True),
        ),
    ]
