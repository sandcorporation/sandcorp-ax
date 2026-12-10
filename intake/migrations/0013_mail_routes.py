"""업무 정의의 허용 메일 길(목록)과 관리자 설정의 지금 쓰는 길.

앞으로: 메일로 받는 정의는 허용 받기 {forward}, 메일로 답하는 정의는 허용 보내기 {ours}.
기존 설정 줄은 forward·ours. 뒤로: 허용 목록의 첫 길을 옛 한 칸(`inlet`·`outlet`)에.
행을 고친 뒤 같은 트랜잭션에서 표를 ALTER 하므로 미룬 제약을 먼저 확인한다(`SET CONSTRAINTS`).
"""

from django.db import migrations, models

# 상태 렌더링(RunPython)을 피해 SQL 로 — 마이그레이션 왕복 시험의 CPU 를 아낀다.
FORWARD = """
SET CONSTRAINTS ALL IMMEDIATE;
UPDATE intake_flowdef SET inlets = '["forward"]'::jsonb WHERE source = 'mail';
UPDATE intake_flowdef SET outlets = '["ours"]'::jsonb WHERE target = 'mail_reply';
UPDATE intake_flowsettings SET mail_route = 'forward', reply_route = 'ours';
"""
BACKWARD = """
SET CONSTRAINTS ALL IMMEDIATE;
UPDATE intake_flowdef SET
  inlet = CASE WHEN source = 'mail' THEN coalesce(inlets ->> 0, '') ELSE '' END,
  outlet = CASE WHEN target = 'mail_reply' THEN coalesce(outlets ->> 0, '') ELSE '' END;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("intake", "0012_drop_flow_settings_slack"),
    ]

    operations = [
        migrations.AddField(
            model_name="flowdef",
            name="inlets",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="flowdef",
            name="outlets",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="flowsettings",
            name="mail_route",
            field=models.CharField(blank=True, max_length=16),
        ),
        migrations.AddField(
            model_name="flowsettings",
            name="reply_route",
            field=models.CharField(blank=True, max_length=16),
        ),
        migrations.RunSQL(FORWARD, BACKWARD),
        migrations.RemoveField(model_name="flowdef", name="inlet"),
        migrations.RemoveField(model_name="flowdef", name="outlet"),
    ]
