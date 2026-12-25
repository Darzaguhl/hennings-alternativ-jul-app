from django.db import migrations

# First drafts for the organisers to correct, in the dashboard (Oppgaver). Only an empty text is filled in.
DRAFTS = {
    "Betjene buffét": "Holde buffeten ryddig og påfylt, og hjelpe gjestene med å forsyne seg.",
    "Forberedelser": "Praktisk arbeid før julaften: bære, rigge, pynte og gjøre klart.",
    "Gjestegarderobe": "Ta imot yttertøy og bagasje fra gjestene, og holde orden i garderoben.",
    "Gjestetoaletter": "Holde gjestetoalettene rene og fylle på gjennom vakten.",
    "Hva som helst": "Du hjelper der det trengs mest.",
    "Hvile/sovesaler": "Holde det rolig og trygt der gjestene hviler eller sover.",
    "Julegaver": "Sortere, pakke og dele ut julegaver til gjestene.",
    "Kaldkjøkken": "Lage og anrette kald mat.",
    "Kokk": "Lede matlagingen. For deg som er vant til å lage mat til mange.",
    "Lydtekniker": "Rigge og styre lyd til musikk og underholdning. Du bør ha gjort det før.",
    "Oppvask": "Vaske opp og holde orden, så det alltid er rent servise.",
    "Rydding": "Rydde, vaske og pakke ned etter arrangementet.",
    "Servering/rydding i festsalen": "Servere, rydde bord og være til stede blant gjestene i festsalen.",
    "Sikkerhet": "Passe på at alle har det trygt: stå ved inngangen, holde oversikt og roe ned ved behov.",
    "Sykepleie/helse/lege": "Gi førstehjelp og helsehjelp. For deg med helsefaglig bakgrunn.",
    "Varmkjøkken": "Lage varm mat og holde den klar til servering.",
    "Vertskap": "Ønske velkommen, slå av en prat med gjestene og hjelpe der det trengs.",
}


def fill(apps, schema_editor):
    Skill = apps.get_model("api", "Skill")
    for name, text in DRAFTS.items():
        Skill.objects.filter(name=name, summary="").update(summary=text)


class Migration(migrations.Migration):
    dependencies = [("api", "0089_skill_summary")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
