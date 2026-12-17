"""Demo data generator: fake athletes only (Faker, uk_UA). Never real data."""

from __future__ import annotations

import io
import random
from datetime import date, timedelta
from decimal import Decimal

from PIL import Image, ImageDraw
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.models import UserClub
from app.core.rbac.permissions import Role
from app.core.storage import current_storage, new_key, put_for_row
from app.core.storage.images import square_photo
from app.modules.athletes.models import (
    Athlete,
    AthleteParent,
    AthleteStatus,
    IdDocType,
    MemberClub,
    ParentRelation,
    Sex,
    WeightEntry,
    member_club_coach,
)
from app.modules.athletes.service import DisciplineService, rebuild_search, relation_of

PALETTES = [
    ((99, 102, 241), (236, 72, 153)),
    ((14, 165, 233), (34, 197, 94)),
    ((249, 115, 22), (234, 179, 8)),
    ((139, 92, 246), (59, 130, 246)),
    ((244, 63, 94), (251, 146, 60)),
]
RELATIONS = ["мати", "батько", "бабуся", "дідусь", "брат", "сестра"]
# Fictional demo clubs (no real club names): (name, short name, city, color).
DEMO_CLUBS = [
    ("Демо-клуб «Північ»", "Північ", "Київ", "blue"),
    ("Демо-клуб «Схід»", "Схід", "Харків", "orange"),
    ("Демо-клуб «Захід»", "Захід", "Львів", "emerald"),
]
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


def _identity(a: Athlete, rng: random.Random, today: date, minor: bool) -> None:
    """Fake personal documents (random digits, never real)."""
    if rng.random() < 0.25:
        return
    if minor and a.birth_date and rng.random() < 0.8:
        a.birth_cert_series = "I-" + rng.choice(["КВ", "ХА", "ЛВ"])
        a.birth_cert_number = f"{rng.randint(100000, 999999)}"
        a.birth_cert_issued_by = "Демо-відділ ДРАЦС"
        a.birth_cert_issued_on = a.birth_date + timedelta(days=rng.randint(5, 40))
    if not minor or rng.random() < 0.3:
        if rng.random() < 0.6:
            a.id_doc_type = IdDocType.ID_CARD.value
            a.id_doc_number = f"{rng.randint(100000000, 999999999)}"
            a.id_doc_record_no = f"{rng.randint(19000000, 20991231)}-{rng.randint(10000, 99999)}"
            a.id_doc_issued_by = str(rng.randint(1000, 9999))
        else:
            a.id_doc_type = IdDocType.PASSPORT_BOOK.value
            a.id_doc_series = rng.choice(["КВ", "МЕ", "НС"])
            a.id_doc_number = f"{rng.randint(100000, 999999)}"
            a.id_doc_issued_by = "Демо-районний відділ"
        issued = today - timedelta(days=rng.randint(100, 3000))
        a.id_doc_issued_on = issued
        if a.id_doc_type == IdDocType.ID_CARD.value:
            a.id_doc_valid_until = issued + timedelta(days=3652)
        if rng.random() < 0.7:
            a.tax_number = f"{rng.randint(1000000000, 9999999999)}"
    if rng.random() < 0.4:
        a.sport_passport_number = f"{rng.randint(10000, 99999)}"
        a.sport_passport_issued_on = today - timedelta(days=rng.randint(30, 1500))


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    from faker import Faker

    fake = Faker("uk_UA")
    rng = random.Random()
    storage = current_storage()
    disciplines = list(DisciplineService(db, ctx).list(active_only=True))
    today = ctx.today()
    clubs = list(
        db.scalars(
            select(MemberClub).where(
                MemberClub.club_id == ctx.club_id, MemberClub.deleted_at.is_(None)
            )
        )
    )
    for i, (name, short, city, color) in enumerate(DEMO_CLUBS if not clubs else []):
        mc = MemberClub(
            club_id=ctx.club_id, name=name, short_name=short, city=city, color=color, sort_order=i
        )
        db.add(mc)
        clubs.append(mc)
    db.flush()
    _assign_coaches(db, ctx, clubs)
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
            # The emergency contact is the first parent; about half of the parents'
            # numbers were checked by a coach: both states show.
            first = AthleteParent(
                club_id=ctx.club_id,
                position=0,
                name=a.emergency_name,
                relation=relation_of(a.emergency_relationship) or ParentRelation.OTHER.value,
                phone=a.emergency_phone,
            )
            if rng.random() < 0.5:
                first.verified_at = utcnow() - timedelta(days=rng.randint(1, 120))
                first.verified_by = ctx.actor.user_id
            a.parent_rows.append(first)
            if rng.random() < 0.3:
                a.parent_rows.append(
                    AthleteParent(
                        club_id=ctx.club_id,
                        position=1,
                        name=f"{fake.first_name()} {a.last_name}",
                        relation=rng.choice(list(ParentRelation)).value,
                        phone=f"+38066{rng.randint(1000000, 9999999)}",
                        email=fake.free_email() if rng.random() < 0.5 else None,
                    )
                )
            if a.consent_given:
                a.consent_date = a.joined_date
        elif rng.random() < 0.5:
            a.emergency_name = fake.name()
            a.emergency_relationship = rng.choice(RELATIONS)
            a.emergency_phone = f"+38063{rng.randint(1000000, 9999999)}"
        if rng.random() < 0.9:
            a.member_club_id = rng.choice(clubs).id
        _identity(a, rng, today, minor)
        a.disciplines = rng.sample(disciplines, k=min(len(disciplines), rng.randint(1, 3)))
        rebuild_search(a)
        if rng.random() < 0.7:
            processed = square_photo(_avatar(rng))
            a.photo_key = new_key(ctx.club_id, "athletes", "jpg")
            a.photo_thumb_key = new_key(ctx.club_id, "athletes", "jpg")
            put_for_row(db, storage, a.photo_key, processed.full)
            put_for_row(db, storage, a.photo_thumb_key, processed.thumb)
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


def _assign_coaches(db: Session, ctx: ClubContext, clubs: list[MemberClub]) -> None:
    """Coaches see only athletes of their member clubs: give unassigned coaches one each."""
    if not clubs:
        return
    assigned = set(db.scalars(select(member_club_coach.c.user_id)))
    coaches = [
        uid
        for uid in db.scalars(
            select(UserClub.user_id).where(
                UserClub.club_id == ctx.club_id, UserClub.role == Role.COACH.value
            )
        )
        if uid not in assigned
    ]
    if coaches:
        db.execute(
            insert(member_club_coach),
            [
                {"member_club_id": clubs[i % len(clubs)].id, "user_id": uid}
                for i, uid in enumerate(coaches)
            ],
        )
