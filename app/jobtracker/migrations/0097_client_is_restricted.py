from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("jobtracker", "0096_unit_categories"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='client',
            name='is_restricted',
            field=models.BooleanField(default=False, help_text='Only people involved with this client (its account managers and the teams of its jobs) or given access to it know it exists.', verbose_name='Restricted'),
        ),
        migrations.AddField(
            model_name='historicalclient',
            name='is_restricted',
            field=models.BooleanField(default=False, help_text='Only people involved with this client (its account managers and the teams of its jobs) or given access to it know it exists.', verbose_name='Restricted'),
        ),
    ]
