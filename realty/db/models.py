"""Модель данных платформы (PostgreSQL + PostGIS).

Главные решения, отражённые здесь:
- Объект (Property) и объявление (Listing) — разные сущности. Одна квартира
  на трёх площадках = один Property и три Listing.
- Классификация объекта — по кадастру/НСПД: вид объекта, назначение, ВРИ,
  категория земель (поля kind, purpose, permitted_use, land_category).
- У составного объекта «дом с участком» несколько кадастровых номеров
  (таблица PropertyCadastral), и он виден и в «Домах», и в «Участках».
- Поле площадки «Адрес» хранится только справочно (Listing.declared_address)
  и ни на что не влияет.
- Сделки Росреестра хранятся отдельно (RosreestrDeal) и привязываются
  к объекту через DealMatch, если удалось сопоставить.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from geoalchemy2 import Geometry
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# ---------- справочники-перечисления ----------


class Source(str, enum.Enum):
    """Площадка, с которой пришло объявление."""

    AVITO = "avito"
    CIAN = "cian"
    DOMCLICK = "domclick"
    YANDEX_REALTY = "yandex_realty"


class ListingStatus(str, enum.Enum):
    ACTIVE = "active"  # объявление висит на площадке
    ARCHIVED = "archived"  # снято с публикации


class LocationStatus(str, enum.Enum):
    """Как установлено место объекта."""

    BY_CADASTRAL_NUMBER = "by_cadastral_number"  # КН из текста или у дубля
    BY_TEXT_ADDRESS = "by_text_address"  # адрес из текста объявления
    BY_PHOTO = "by_photo"  # распознано на фото (на пилоте отложено)
    NOT_ESTABLISHED = "not_established"  # «место не установлено»: только в таблице


class CadastralSource(str, enum.Enum):
    """Откуда взят кадастровый номер."""

    TEXT = "text"
    DUPLICATE = "duplicate"  # взят у такого же объекта с другой площадки
    ADDRESS_LOOKUP = "address_lookup"  # найден по адресу (ГАР, ФД ГКО, НСПД)
    PHOTO = "photo"
    MODERATOR = "moderator"


class ReviewStatus(str, enum.Enum):
    PENDING = "pending"  # опубликовано с пометкой «Спорное», не проверено
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class Role(str, enum.Enum):
    REALTOR = "realtor"
    APPRAISER = "appraiser"
    ADMIN = "admin"


# ---------- объекты ----------


class Property(Base):
    """Физический объект недвижимости (одна квартира, один участок, дом с участком)."""

    __tablename__ = "property"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Классификация по кадастру/НСПД — главный принцип представления данных.
    kind: Mapped[str | None] = mapped_column(String(64), index=True)  # вид объекта: участок, здание, помещение, сооружение, ОНС, машино-место
    object_type: Mapped[str | None] = mapped_column(String(128), index=True)  # тип/подтип: квартира, жилой дом, гараж…
    purpose: Mapped[str | None] = mapped_column(String(255))  # назначение (для зданий и помещений)
    permitted_use: Mapped[str | None] = mapped_column(Text)  # вид разрешённого использования (ВРИ)
    permitted_use_code: Mapped[str | None] = mapped_column(String(16), index=True)  # код ВРИ по П/0412
    land_category: Mapped[str | None] = mapped_column(String(255), index=True)  # категория земель
    is_composite: Mapped[bool] = mapped_column(Boolean, default=False)  # дом с участком и т. п.

    # Место.
    location_status: Mapped[LocationStatus] = mapped_column(
        Enum(LocationStatus, name="location_status"), default=LocationStatus.NOT_ESTABLISHED, index=True
    )
    address: Mapped[str | None] = mapped_column(Text)  # из НСПД или из текста объявления
    gar_house_id: Mapped[str | None] = mapped_column(String(64), index=True)  # дом по ГАР
    point = mapped_column(Geometry("POINT", srid=4326), nullable=True)
    district: Mapped[str | None] = mapped_column(String(255), index=True)

    # Характеристики (из НСПД в приоритете, из текста — если в НСПД нет).
    area: Mapped[float | None] = mapped_column(Float)
    land_area: Mapped[float | None] = mapped_column(Float)  # для дома с участком
    floor: Mapped[int | None] = mapped_column(Integer)
    floors_total: Mapped[int | None] = mapped_column(Integer)
    rooms: Mapped[int | None] = mapped_column(Integer)
    build_year: Mapped[int | None] = mapped_column(Integer)
    wall_material: Mapped[str | None] = mapped_column(String(255))

    # Дополнительные колонки, свои для каждого типа (коммуникации, состояние,
    # положение относительно красной линии…). Набор колонок для показа
    # настраивается отдельно, без изменения схемы базы.
    extra: Mapped[dict] = mapped_column(JSONB, default=dict)

    is_disputed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)  # пометка «Спорное»

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    cadastral_numbers: Mapped[list[PropertyCadastral]] = relationship(back_populates="real_property", cascade="all, delete-orphan")
    listings: Mapped[list[Listing]] = relationship(back_populates="real_property")

    __table_args__ = (Index("ix_property_point", "point", postgresql_using="gist"),)


class PropertyCadastral(Base):
    """Кадастровый номер объекта со сведениями НСПД.

    У квартиры — одна строка, у дома с участком — две (дом и участок).
    """

    __tablename__ = "property_cadastral"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    property_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"), index=True)
    number: Mapped[str] = mapped_column(String(32), index=True)  # «52:18:0060123:456»
    source: Mapped[CadastralSource] = mapped_column(Enum(CadastralSource, name="cadastral_source"))

    # Сведения НСПД по этому номеру.
    kind: Mapped[str | None] = mapped_column(String(64))
    cadastral_value: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    area: Mapped[float | None] = mapped_column(Float)
    nspd_data: Mapped[dict] = mapped_column(JSONB, default=dict)  # полный ответ НСПД
    boundary = mapped_column(Geometry("GEOMETRY", srid=4326), nullable=True)  # контур для карты
    nspd_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    real_property: Mapped[Property] = relationship(back_populates="cadastral_numbers")

    __table_args__ = (UniqueConstraint("property_id", "number"),)


# ---------- объявления ----------


class Listing(Base):
    """Объявление на конкретной площадке."""

    __tablename__ = "listing"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source: Mapped[Source] = mapped_column(Enum(Source, name="source"))
    external_id: Mapped[str] = mapped_column(String(64))  # номер объявления на площадке
    url: Mapped[str] = mapped_column(Text)  # ссылка на оригинал
    property_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("property.id"), index=True)

    status: Mapped[ListingStatus] = mapped_column(Enum(ListingStatus, name="listing_status"), default=ListingStatus.ACTIVE, index=True)
    category: Mapped[str | None] = mapped_column(String(255))  # категория площадки, до сопоставления с кадастром
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    current_price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))

    # Справочно, ни на что не влияет: поле «Адрес» карточки площадки.
    declared_address: Mapped[str | None] = mapped_column(Text)

    # Ссылки на фото храним, сами фото — нет. OCR на пилоте отложен:
    # photos_processed=False значит «фото не обработаны», вернёмся позже.
    photo_urls: Mapped[list] = mapped_column(JSONB, default=list)
    photo_hashes: Mapped[list] = mapped_column(JSONB, default=list)  # «отпечатки» для поиска дублей
    photos_processed: Mapped[bool] = mapped_column(Boolean, default=False)

    real_property: Mapped[Property | None] = relationship(back_populates="listings")
    snapshots: Mapped[list[ListingSnapshot]] = relationship(back_populates="listing", cascade="all, delete-orphan")

    __table_args__ = (UniqueConstraint("source", "external_id"),)

    @property
    def exposure_days(self) -> int | None:
        end = self.removed_at or self.last_seen_at
        if not end or not self.first_seen_at:
            return None
        return (end - self.first_seen_at).days


class ListingSnapshot(Base):
    """Снимок объявления при обходе: цена и текст. Новый снимок — только при изменении."""

    __tablename__ = "listing_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("listing.id", ondelete="CASCADE"), index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    description: Mapped[str | None] = mapped_column(Text)  # для обработки; пользователям не показываем
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict)  # извлечённые характеристики
    raw_path: Mapped[str | None] = mapped_column(Text)  # где лежит сырая карточка

    listing: Mapped[Listing] = relationship(back_populates="snapshots")


# ---------- сделки Росреестра ----------


class RosreestrDeal(Base):
    """Строка открытых данных Росреестра о сделке.

    Номера дома нет; дата — только квартал года.
    """

    __tablename__ = "rosreestr_deal"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    year_quarter: Mapped[str] = mapped_column(String(7), index=True)  # «2025-Q3»
    period_start: Mapped[date] = mapped_column(Date, index=True)  # начало квартала — для фильтра периода
    period_end: Mapped[date] = mapped_column(Date, index=True)
    cadastral_quarter: Mapped[str | None] = mapped_column(String(24), index=True)
    street: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str | None] = mapped_column(String(64), index=True)  # вид объекта
    build_year: Mapped[int | None] = mapped_column(Integer)
    floor: Mapped[int | None] = mapped_column(Integer)
    area: Mapped[float | None] = mapped_column(Float)
    price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    contract_type: Mapped[str | None] = mapped_column(String(255))
    raw: Mapped[dict] = mapped_column(JSONB, default=dict)  # исходная строка целиком
    quarter_point = mapped_column(Geometry("POINT", srid=4326), nullable=True)  # центр кадастрового квартала
    is_outlier: Mapped[bool] = mapped_column(Boolean, default=False)

    match: Mapped[DealMatch | None] = relationship(back_populates="deal", uselist=False)


class DealMatch(Base):
    """Привязка сделки Росреестра к объекту (и к его снятому объявлению)."""

    __tablename__ = "deal_match"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("rosreestr_deal.id", ondelete="CASCADE"), unique=True)
    property_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("property.id"), index=True)
    listing_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("listing.id"))
    confidence: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(64))

    deal: Mapped[RosreestrDeal] = relationship(back_populates="match")


# ---------- модерация ----------


class DuplicateReview(Base):
    """Спорный случай: объект уже опубликован с пометкой «Спорное», ждёт решения модератора."""

    __tablename__ = "duplicate_review"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # «duplicate» или «nspd_binding»
    listing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("listing.id"), index=True)
    candidate_property_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("property.id"))
    score: Mapped[float] = mapped_column(Float)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)  # какие признаки совпали
    status: Mapped[ReviewStatus] = mapped_column(Enum(ReviewStatus, name="review_status"), default=ReviewStatus.PENDING, index=True)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------- пользователи ----------


class User(Base):
    __tablename__ = "app_user"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    email_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    role: Mapped[Role] = mapped_column(Enum(Role, name="role"), default=Role.APPRAISER)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
