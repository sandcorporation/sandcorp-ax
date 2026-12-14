"""단어지도(0004·0005)로 옮긴 옛 열과 표를 지운다. 되돌리면 빈 열·빈 표로만 돌아온다."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("orders", "0005_fill_words")]

    operations = [
        migrations.RemoveField(model_name="product", name="aliases"),
        migrations.DeleteModel(name="UnitMemory"),
        migrations.DeleteModel(name="VagueWord"),
    ]
