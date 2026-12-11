"""Demo data generator: fake athletes only (Faker, uk_UA). Never real data."""

from __future__ import annotations

import io
import random
from datetime import date, timedelta
from decimal import Decimal

from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.storage import current_storage, new_key
from app.core.storage.images import square_photo
from app.modules.athletes.models import Athlete, AthleteStatus, Sex, WeightEntry
from app.modules.athletes.service import DisciplineService, rebuild_search

PALETTES = [
    ((99, 102, 241), (236, 72, 153)),
    ((14, 165, 233), (34, 197, 94)),
    ((249, 115, 22), (234, 179, 8)),
    ((139, 92, 246), (59, 130, 246)),
    ((244, 63, 94), (251, 146, 60)),
]
RELATIONS = ["мати", "батько", "бабуся", "дідусь", "брат", "сестра"]
WEIGHT_CLASSES = ["-57", "-64", "-70", "-76", "-82", "-88", "-94", "+94"]


def _avatar(rng: random.Random) -> bytes:
    a, b = rng.choice(PALETTES)
    img = Image.new("RGB", (480, 480))
    draw = ImageDraw.Draw(img)
    for y in range(480):
        t = y / 479
        draw.line([(0, y), (480, y)], fill=tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)))
    # A simple silhouette so demo cards look like portraits.
    draw.ellipse((170, 90, 310, 230), fill=(255, 255, 255, 200))
    draw.ellipse((90, 250, 390, 560), fill=(255, 255, 255, 200))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    from faker import Faker

    fake = Faker("uk_UA")
    rng = random.Random()  # noqa: S311 - demo data
    storage = current_storage()
    disciplines = list(DisciplineService(db, ctx).list(active_only=True))
    today = date.today()
    for _ in range(count):
        sex = rng.choice([Sex.MALE, Sex.MALE, Sex.FEMALE])
        male = sex == Sex.MALE
        age = rng.choice(
            [
                rng.randint(6, 11),
                rng.randint(12, 17),
                rng.randint(18, 29),
                rng.randint(18, 29),
                rng.randint(30, 48),
            ]
        )
        birth = today - timedelta(days=age * 365 + rng.randint(0, 364))
        minor = age < 18
        a = Athlete(
            club_id=ctx.club_id,
            last_name=fake.last_name_male() if male else fake.last_name_female(),
            first_name=fake.first_name_male() if male else fake.first_name_female(),
            patronymic=(fake.middle_name_male() if male else fake.middle_name_female())
            if rng.random() < 0.8
            else None,
            nickname=fake.word().capitalize() if rng.random() < 0.15 else None,
            birth_date=birth,
            sex=sex.value,
            status=rng.choices(
                [AthleteStatus.ACTIVE, AthleteStatus.PAUSED, AthleteStatus.LEFT], [8, 1, 1]
            )[0].value,
            joined_date=today - timedelta(days=rng.randint(30, 6 * 365)),
            weight_class_target=rng.choice(WEIGHT_CLASSES)
            if not minor and rng.random() < 0.5
            else None,
            phone=f"+38067{rng.randint(1000000, 9999999)}",
            email=fake.free_email() if rng.random() < 0.6 else None,
            address=fake.address().replace("\n", ", ") if rng.random() < 0.7 else None,
            notes=fake.sentence() if rng.random() < 0.3 else None,
            consent_given=minor and rng.random() < 0.75,
        )
        if minor:
            a.emergency_name = f"{fake.first_name()} {a.last_name}"
            a.emergency_relationship = rng.choice(RELATIONS)
            a.emergency_phone = f"+38050{rng.randint(1000000, 9999999)}"
            if a.consent_given:
                a.consent_date = a.joined_date
        elif rng.random() < 0.5:
            a.emergency_name = fake.name()
            a.emergency_relationship = rng.choice(RELATIONS)
            a.emergency_phone = f"+38063{rng.randint(1000000, 9999999)}"
        a.disciplines = rng.sample(disciplines, k=min(len(disciplines), rng.randint(1, 3)))
        rebuild_search(a)
        if rng.random() < 0.7:
            processed = square_photo(_avatar(rng))
            a.photo_key = new_key(ctx.club_id, "athletes", "jpg")
            a.photo_thumb_key = new_key(ctx.club_id, "athletes", "jpg")
            storage.put(a.photo_key, processed.full)
            storage.put(a.photo_thumb_key, processed.thumb)
        db.add(a)
        db.flush()

        base = Decimal(str(round(20 + age * 2.2 if minor else rng.uniform(55, 105), 1)))
        n = rng.randint(1, 8)
        for i in range(n):
            w = base + Decimal(str(round(rng.uniform(-2.5, 2.5), 1)))
            db.add(
                WeightEntry(
                    club_id=ctx.club_id,
                    athlete_id=a.id,
                    measured_on=today - timedelta(days=(n - i) * rng.randint(20, 45)),
                    weight_kg=w,
                )
            )
            a.current_weight_kg = w
    db.flush()
