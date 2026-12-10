"""Модель данных платформы (PostgreSQL + PostGIS), приведённая к нормальным формам.

Как проверялись нормальные формы — подробно в docs/database.md. Коротко:
- 1НФ: в ячейках только атомарные значения. Нет списков и «мешков» JSON
  с данными, по которым ведётся поиск: фото, характеристики, кадастровые
  номера вынесены в отдельные таблицы. JSON остаётся только как архивная
  копия исходного ответа (raw_*), по ней не ищем и не считаем.
- 2НФ: в таблицах с составным ключом каждое поле зависит от всего ключа.
  Сведения НСПД зависят только от кадастрового номера, поэтому живут
  в cadastral_object, а не в связке «объект—номер».
- 3НФ и НФБК: нет полей, которые выводятся из других неключевых полей.
  Название ВРИ — в справочнике по коду; центр кадастрового квартала —
  в таблице кварталов; статус «в архиве» выводится из даты снятия;
  текущая цена — из последнего снимка; пометка «Спорное» — из очереди
  модерации. Такие значения отдаются через представления (VIEW), а не
  хранятся второй раз.

Главные смысловые решения:
- Объект (property) и объявление (listing) разделены.
- Классификация — по кадастру и НСПД (вид объекта, назначение, ВРИ, категория земель).
- У дома с участком несколько кадастровых номеров (property_cadastral).
- Поле площадки «Адрес» хранится справочно (listing.declared_address).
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
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Computed,
    Date,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def pg_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """Тип-перечисление PostgreSQL, хранящий значения («pending»), а не имена («PENDING»)."""
    return Enum(enum_cls, name=name, values_callable=lambda e: [item.value for item in e])


# =====================================================================
# Перечисления (короткие фиксированные списки значений)
# =====================================================================


class Source(str, enum.Enum):
    """Площадка, с которой пришло объявление."""

    AVITO = "avito"
    CIAN = "cian"
    DOMCLICK = "domclick"
    YANDEX_REALTY = "yandex_realty"


class LocationStatus(str, enum.Enum):
    """Как установлено место объекта."""

    BY_CADASTRAL_NUMBER = "by_cadastral_number"
    BY_TEXT_ADDRESS = "by_text_address"
    BY_PHOTO = "by_photo"  # на пилоте не используется: OCR отложен
    NOT_ESTABLISHED = "not_established"  # «место не установлено»: только в таблице


class CadastralSource(str, enum.Enum):
    """Откуда у объекта взялся кадастровый номер."""

    TEXT = "text"
    DUPLICATE = "duplicate"
    ADDRESS_LOOKUP = "address_lookup"
    PHOTO = "photo"
    MODERATOR = "moderator"


class CadastralRole(str, enum.Enum):
    """Роль номера в объекте: у дома с участком их два."""

    MAIN = "main"  # квартира, участок, здание — единственный номер
    BUILDING = "building"  # дом в составном объекте
    LAND = "land"  # участок под домом


class DataSource(str, enum.Enum):
    """Откуда взяты сведения о кадастровом объекте."""

    NSPD = "nspd"
    FD_GKO = "fd_gko"  # фонд данных государственной кадастровой оценки


class AddressLevel(str, enum.Enum):
    HOUSE = "house"  # здание
    ROOM = "room"  # помещение (квартира)
    STEAD = "stead"  # земельный участок


class PeriodPrecision(str, enum.Enum):
    """Точность даты сделки Росреестра."""

    QUARTER = "quarter"  # квартальные наборы с 2024 года
    MONTH = "month"  # архив до 2023 года (regDate «2011-07»)
    DAY = "day"  # архив аренды (точная дата регистрации)


class DealDocType(str, enum.Enum):
    DKP = "ДКП"  # купля-продажа
    DDU = "ДДУ"  # долевое участие (новостройки)
    DA = "ДА"  # аренда (в наборах версии 2 и в архиве)


class TorgiBidKind(str, enum.Enum):
    """Что продаётся на торгах. Цены продажи и аренды несравнимы между собой."""

    SALE = "sale"  # продажа в собственность
    LEASE = "lease"  # право аренды (цена — обычно годовая плата)


class ReviewKind(str, enum.Enum):
    DUPLICATE = "duplicate"  # одно ли это и то же
    NSPD_BINDING = "nspd_binding"  # правильный ли объект НСПД выбран


class ReviewStatus(str, enum.Enum):
    PENDING = "pending"  # на сайте с пометкой «Спорное», не проверено
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class Role(str, enum.Enum):
    REALTOR = "realtor"
    APPRAISER = "appraiser"
    ADMIN = "admin"


class ValueType(str, enum.Enum):
    TEXT = "text"
    NUMBER = "number"
    BOOLEAN = "boolean"


# =====================================================================
# Справочники кадастра (классификация объектов — главный принцип)
# =====================================================================


class ObjectKind(Base):
    """Вид объекта недвижимости по ЕГРН: земельный участок, здание, помещение,
    сооружение, объект незавершённого строительства, машино-место."""

    __tablename__ = "object_kind"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)


class PermittedUse(Base):
    """Классификатор видов разрешённого использования (приказ Росреестра П/0412)."""

    __tablename__ = "permitted_use"

    code: Mapped[str] = mapped_column(String(16), primary_key=True)  # «2.1», «13.2»…
    name: Mapped[str] = mapped_column(Text)
    parent_code: Mapped[str | None] = mapped_column(ForeignKey("permitted_use.code"))


class LandCategory(Base):
    """Категория земель: земли населённых пунктов, сельхозназначения и т. д."""

    __tablename__ = "land_category"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)


class Region(Base):
    __tablename__ = "region"

    code: Mapped[str] = mapped_column(String(2), primary_key=True)  # «52»
    name: Mapped[str] = mapped_column(String(255))


class District(Base):
    """Район (муниципальное образование) с границей: район объекта определяется по точке."""

    __tablename__ = "district"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    region_code: Mapped[str] = mapped_column(ForeignKey("region.code"))
    name: Mapped[str] = mapped_column(String(255))
    boundary = mapped_column(Geometry("MULTIPOLYGON", srid=4326))

    __table_args__ = (UniqueConstraint("region_code", "name"),)


class CadastralQuarter(Base):
    """Кадастровый квартал. Его центр — место на карте для сделок без номера дома."""

    __tablename__ = "cadastral_quarter"

    number: Mapped[str] = mapped_column(String(24), primary_key=True)  # «52:18:0060123»
    region_code: Mapped[str] = mapped_column(ForeignKey("region.code"))
    centroid = mapped_column(Geometry("POINT", srid=4326), nullable=True)
    boundary = mapped_column(Geometry("MULTIPOLYGON", srid=4326), nullable=True)


# =====================================================================
# Кадастровые объекты (сведения НСПД) — зависят только от номера
# =====================================================================


class CadastralObject(Base):
    """Объект ЕГРН/НСПД по кадастровому номеру.

    Все поля зависят только от номера (первичного ключа) — это и есть 2НФ:
    одни и те же сведения не повторяются у каждого объявления.
    """

    __tablename__ = "cadastral_object"

    number: Mapped[str] = mapped_column(String(32), primary_key=True)  # «52:18:0060123:456»
    # Квартал — первые три части номера. Вычисляется базой из номера,
    # поэтому противоречия «номер из одного квартала, квартал другой» не бывает.
    quarter_number: Mapped[str] = mapped_column(
        String(24),
        ForeignKey("cadastral_quarter.number"),
        Computed("split_part(number, ':', 1) || ':' || split_part(number, ':', 2) || ':' || split_part(number, ':', 3)", persisted=True),
        index=True,
    )
    data_source: Mapped[DataSource] = mapped_column(pg_enum(DataSource, "data_source"), server_default="nspd")
    kind_code: Mapped[str | None] = mapped_column(ForeignKey("object_kind.code"), index=True)
    purpose: Mapped[str | None] = mapped_column(String(255))  # назначение здания/помещения
    permitted_use_code: Mapped[str | None] = mapped_column(ForeignKey("permitted_use.code"), index=True)
    permitted_use_text: Mapped[str | None] = mapped_column(Text)  # ВРИ «по документу», если не совпал с классификатором
    land_category_code: Mapped[str | None] = mapped_column(ForeignKey("land_category.code"), index=True)
    address: Mapped[str | None] = mapped_column(Text)  # адрес по НСПД
    area: Mapped[float | None] = mapped_column(Float)
    cadastral_value: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    floors: Mapped[int | None] = mapped_column(SmallInteger)
    floor: Mapped[str | None] = mapped_column(String(32))  # этаж помещения: бывает «1, 2», «подвал»
    build_year: Mapped[int | None] = mapped_column(SmallInteger)
    wall_material: Mapped[str | None] = mapped_column(String(255))
    point = mapped_column(Geometry("POINT", srid=4326), nullable=True)
    boundary = mapped_column(Geometry("GEOMETRY", srid=4326), nullable=True)  # контур для карты
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_nspd: Mapped[dict | None] = mapped_column(JSONB)  # архивная копия ответа НСПД, в запросах не используется

    # Пространственные индексы (GiST) на геометрию GeoAlchemy2 создаёт сам.


# =====================================================================
# Объекты платформы
# =====================================================================


class Property(Base):
    """Физический объект в нашей базе: квартира, участок, дом с участком.

    Кадастровые сведения не копируются сюда, а берутся из cadastral_object
    через property_cadastral. Здесь — только то, что относится к самому
    объекту платформы.
    """

    __tablename__ = "property"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))
    kind_code: Mapped[str | None] = mapped_column(ForeignKey("object_kind.code"), index=True)  # для объектов без КН — из категории площадки
    object_type: Mapped[str | None] = mapped_column(String(64), index=True)  # квартира, комната, жилой дом, гараж…
    is_composite: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))  # дом с участком: виден и в «Домах», и в «Участках»
    location_status: Mapped[LocationStatus] = mapped_column(
        pg_enum(LocationStatus, "location_status"), default=LocationStatus.NOT_ESTABLISHED, server_default="not_established", index=True
    )
    # Адрес и точка — только для объектов без КН (адрес из текста объявления).
    # У объектов с КН адрес и точка берутся из cadastral_object.
    text_address: Mapped[str | None] = mapped_column(Text)
    gar_house_id: Mapped[str | None] = mapped_column(String(64), index=True)
    text_point = mapped_column(Geometry("POINT", srid=4326), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    cadastral_links: Mapped[list[PropertyCadastral]] = relationship(back_populates="real_property", cascade="all, delete-orphan")
    listings: Mapped[list[Listing]] = relationship(back_populates="real_property")
    attributes: Mapped[list[PropertyAttribute]] = relationship(cascade="all, delete-orphan")


class PropertyCadastral(Base):
    """Связь «объект платформы — кадастровый номер». Ключ составной; кроме него
    здесь только то, что зависит от пары целиком: роль номера и откуда он взят."""

    __tablename__ = "property_cadastral"

    property_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"), primary_key=True)
    cadastral_number: Mapped[str] = mapped_column(ForeignKey("cadastral_object.number"), primary_key=True)
    role: Mapped[CadastralRole] = mapped_column(pg_enum(CadastralRole, "cadastral_role"), default=CadastralRole.MAIN, server_default="main")
    source: Mapped[CadastralSource] = mapped_column(pg_enum(CadastralSource, "cadastral_source"))

    real_property: Mapped[Property] = relationship(back_populates="cadastral_links")
    cadastral_object: Mapped[CadastralObject] = relationship()

    # Один кадастровый номер — один объект платформы (это и есть правило склейки дублей).
    # Поэтому номер сам по себе — ключ, и роль/источник от него зависят законно (НФБК).
    __table_args__ = (UniqueConstraint("cadastral_number", name="uq_cadastral_number_one_property"),)


# ---------- расширяемые характеристики: свои для каждого типа ----------


class AttributeDefinition(Base):
    """Описание дополнительной характеристики (колонки) и для каких типов она нужна.

    Новая колонка (например, «коммуникации», «состояние/ремонт», «положение
    относительно красной линии») добавляется строкой в этот справочник,
    без изменения структуры базы.
    """

    __tablename__ = "attribute_definition"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)  # «utilities», «renovation», «red_line»
    title: Mapped[str] = mapped_column(String(255))  # заголовок колонки
    value_type: Mapped[ValueType] = mapped_column(pg_enum(ValueType, "value_type"))
    unit: Mapped[str | None] = mapped_column(String(32))


class AttributeForType(Base):
    """Какие дополнительные колонки показывать для какого типа объекта и в каком порядке."""

    __tablename__ = "attribute_for_type"

    attribute_code: Mapped[str] = mapped_column(ForeignKey("attribute_definition.code"), primary_key=True)
    object_type: Mapped[str] = mapped_column(String(64), primary_key=True)
    position: Mapped[int] = mapped_column(SmallInteger)

    # У типа на каждом месте одна колонка: (тип, место) — тоже ключ.
    __table_args__ = (UniqueConstraint("object_type", "position"),)


class PropertyAttribute(Base):
    """Значение дополнительной характеристики объекта. Одна строка — одно значение (1НФ)."""

    __tablename__ = "property_attribute"

    property_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"), primary_key=True)
    attribute_code: Mapped[str] = mapped_column(ForeignKey("attribute_definition.code"), primary_key=True)
    value_text: Mapped[str | None] = mapped_column(Text)
    value_number: Mapped[float | None] = mapped_column(Float)
    value_bool: Mapped[bool | None] = mapped_column(Boolean)
    source_listing_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("listing.id"))  # из какого объявления взято

    __table_args__ = (
        CheckConstraint(
            "(value_text IS NOT NULL)::int + (value_number IS NOT NULL)::int + (value_bool IS NOT NULL)::int = 1",
            name="one_value",
        ),
    )


# =====================================================================
# Объявления
# =====================================================================


class Listing(Base):
    """Объявление на конкретной площадке.

    Статус «в архиве» не хранится отдельно: объявление в архиве, если
    заполнена дата снятия (removed_at). Текущая цена — цена последнего
    снимка. Оба значения отдаёт представление listing_current.
    """

    __tablename__ = "listing"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))
    source: Mapped[Source] = mapped_column(pg_enum(Source, "source"))
    external_id: Mapped[str] = mapped_column(String(64))  # номер объявления на площадке
    url: Mapped[str] = mapped_column(Text)  # ссылка на оригинал
    property_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("property.id"), index=True)
    source_category: Mapped[str | None] = mapped_column(String(255))  # категория на площадке
    declared_address: Mapped[str | None] = mapped_column(Text)  # поле «Адрес»: справочно, ни на что не влияет
    source_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # lastmod из карты сайта площадки
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    real_property: Mapped[Property | None] = relationship(back_populates="listings")
    snapshots: Mapped[list[ListingSnapshot]] = relationship(back_populates="listing", cascade="all, delete-orphan")
    photos: Mapped[list[ListingPhoto]] = relationship(cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("source", "external_id"),
        Index("ix_listing_active", "property_id", postgresql_where="removed_at IS NULL"),
    )


class ListingPhoto(Base):
    """Фото объявления: ссылка и «отпечаток» для поиска дублей. Сами фото не храним."""

    __tablename__ = "listing_photo"

    listing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("listing.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)  # порядковый номер фото в объявлении
    url: Mapped[str] = mapped_column(Text)
    perceptual_hash: Mapped[str | None] = mapped_column(String(32), index=True)
    ocr_done: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))  # на пилоте OCR отложен


class ListingSnapshot(Base):
    """Состояние объявления на момент обхода. Новый снимок — только если цена или текст изменились."""

    __tablename__ = "listing_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("listing.id", ondelete="CASCADE"))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    description: Mapped[str | None] = mapped_column(Text)  # для обработки, пользователям не показываем
    raw_path: Mapped[str | None] = mapped_column(Text)  # где лежит сырая карточка

    listing: Mapped[Listing] = relationship(back_populates="snapshots")
    extracted: Mapped[list[ExtractedValue]] = relationship(cascade="all, delete-orphan")

    __table_args__ = (Index("ix_snapshot_listing_time", "listing_id", "captured_at"),)


class ExtractedValue(Base):
    """Характеристика, извлечённая из конкретного снимка объявления (площадь, этаж,
    КН, адрес из текста…). Одна строка — одно значение с указанием, откуда оно."""

    __tablename__ = "extracted_value"

    snapshot_id: Mapped[int] = mapped_column(ForeignKey("listing_snapshot.id", ondelete="CASCADE"), primary_key=True)
    field: Mapped[str] = mapped_column(String(64), primary_key=True)  # «area», «floor», «cadastral_number»…
    ordinal: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=0, server_default="0")  # если значений несколько (два КН)
    value: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(32))  # «platform_field», «description», «extra_info»
    confidence: Mapped[float | None] = mapped_column(Float)


# =====================================================================
# Сделки Росреестра
# =====================================================================


class RosreestrDeal(Base):
    """Строка открытых данных Росреестра о сделке (см. docs/rosreestr-datasets.md).

    Номера дома и кадастрового номера нет. Дата — начало периода и его точность
    (квартал, месяц или день): конец периода не хранится, его вычисляет
    представление rosreestr_deal_period (иначе нарушение 3НФ).
    Место на карте — центр кадастрового квартала из cadastral_quarter.
    """

    __tablename__ = "rosreestr_deal"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, index=True)
    period_precision: Mapped[PeriodPrecision] = mapped_column(pg_enum(PeriodPrecision, "period_precision"))
    deals_count: Mapped[int] = mapped_column(Integer, server_default="1")  # сколько сделок/объектов в строке
    doc_type: Mapped[DealDocType] = mapped_column(pg_enum(DealDocType, "deal_doc_type"), index=True)
    okato: Mapped[str | None] = mapped_column(String(11))
    district: Mapped[str | None] = mapped_column(String(255))
    city: Mapped[str | None] = mapped_column(String(255))
    quarter_number: Mapped[str | None] = mapped_column(ForeignKey("cadastral_quarter.number"), index=True)
    street: Mapped[str | None] = mapped_column(Text)
    kind_code: Mapped[str | None] = mapped_column(ForeignKey("object_kind.code"), index=True)
    purpose_code: Mapped[str | None] = mapped_column(String(12), index=True)  # назначение (здания, помещения) или вид использования земли
    build_year: Mapped[int | None] = mapped_column(SmallInteger)
    floor_raw: Mapped[str | None] = mapped_column(String(32))  # как в файле: «05», «9-й»
    floor: Mapped[int | None] = mapped_column(SmallInteger)  # очищенное значение
    area: Mapped[float | None] = mapped_column(Float)
    price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))  # 0 — нулевая цена: храним, в средние не включаем
    algorithm_version: Mapped[int] = mapped_column(SmallInteger, server_default="1")  # версии 1 и 2 несравнимы
    source_file: Mapped[str] = mapped_column(Text)  # из какого файла загружено
    is_outlier: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))

    wall_materials: Mapped[list[RosreestrDealWallMaterial]] = relationship(cascade="all, delete-orphan")

    __table_args__ = (
        # Начало периода согласовано с его точностью: квартал начинается 1 января/апреля/июля/октября.
        CheckConstraint(
            "(period_precision = 'day')"
            " OR (period_precision = 'month' AND extract(day FROM period_start) = 1)"
            " OR (period_precision = 'quarter' AND extract(day FROM period_start) = 1"
            "     AND extract(month FROM period_start) IN (1, 4, 7, 10))",
            name="period_start_matches_precision",
        ),
        CheckConstraint("deals_count >= 1", name="deals_count_positive"),
    )


class RosreestrDealWallMaterial(Base):
    """Материал стен сделки. В файле их бывает несколько через «;» — по строке на значение (1НФ)."""

    __tablename__ = "rosreestr_deal_wall_material"

    deal_id: Mapped[int] = mapped_column(ForeignKey("rosreestr_deal.id", ondelete="CASCADE"), primary_key=True)
    material_code: Mapped[str] = mapped_column(String(12), primary_key=True)


class RosreestrSourceFile(Base):
    """Загруженный файл Росреестра: по дате и размеру сборщик понимает, что файл перевыложили."""

    __tablename__ = "rosreestr_source_file"

    path: Mapped[str] = mapped_column(Text, primary_key=True)  # путь относительно /data-sets/
    remote_modified: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    remote_size: Mapped[int] = mapped_column(BigInteger)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    rows_region: Mapped[int] = mapped_column(Integer)  # сколько строк по нашим регионам загружено


class DealMatch(Base):
    """Привязка сделки к объекту.

    Объявление здесь не хранится: оно однозначно определяется объектом
    (снятое объявление этого объекта, ближайшее к кварталу сделки).
    Если хранить и объект, и объявление, то «объявление → объект» было бы
    зависимостью от неключевого поля — нарушение НФБК. Объявление отдаёт
    представление deal_with_listing.
    """

    __tablename__ = "deal_match"

    deal_id: Mapped[int] = mapped_column(ForeignKey("rosreestr_deal.id", ondelete="CASCADE"), primary_key=True)
    property_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("property.id"), index=True)
    confidence: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(64))


# =====================================================================
# Справочник адресов ГАР (бывший ФИАС) — открытые данные ФНС
# =====================================================================


class GarAddress(Base):
    """Адресный объект ГАР: здание, помещение или участок, часто с кадастровым номером.

    Нужен, чтобы по адресу из текста объявления найти кадастровый номер,
    не обращаясь к НСПД. Номер здесь — сведения ГАР, а не ссылка: объекта
    с этим номером может ещё не быть в cadastral_object.
    """

    __tablename__ = "gar_address"

    object_guid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    parent_guid: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("gar_address.object_guid"), index=True)  # помещение → здание
    level: Mapped[AddressLevel] = mapped_column(pg_enum(AddressLevel, "address_level"))
    region_code: Mapped[str] = mapped_column(ForeignKey("region.code"))
    full_address: Mapped[str] = mapped_column(Text)  # нормализованная строка для поиска
    number: Mapped[str | None] = mapped_column(String(64))  # номер дома, квартиры или участка
    cadastral_number: Mapped[str | None] = mapped_column(String(32), index=True)
    is_actual: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


# =====================================================================
# ГИС «Торги» (torgi.gov.ru) — открытые данные
# =====================================================================


class TorgiStatus(Base):
    """Справочник статусов торгов: какой статус означает, что сделка состоялась."""

    __tablename__ = "torgi_status"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)  # статус как в ГИС «Торги»
    is_success: Mapped[bool] = mapped_column(Boolean)  # торги состоялись, есть итоговая цена


class TorgiLot(Base):
    """Лот торгов: продажа или аренда государственного, муниципального
    имущества и земли, имущества должников.

    У лота обычно есть кадастровый номер — по нему лот соединяется
    с cadastral_object и объектом платформы без отдельной ссылки.
    Итоговая цена торгов — реальная цена сделки.
    """

    __tablename__ = "torgi_lot"

    lot_id: Mapped[str] = mapped_column(String(64), primary_key=True)  # идентификатор лота в ГИС «Торги»
    notice_number: Mapped[str] = mapped_column(String(64), index=True)  # номер извещения
    bid_kind: Mapped[TorgiBidKind] = mapped_column(pg_enum(TorgiBidKind, "torgi_bid_kind"), index=True)
    status: Mapped[str] = mapped_column(ForeignKey("torgi_status.code"), index=True)  # приём заявок, состоялся, не состоялся…
    cadastral_number: Mapped[str | None] = mapped_column(String(32), index=True)
    region_code: Mapped[str] = mapped_column(ForeignKey("region.code"))
    address: Mapped[str | None] = mapped_column(Text)
    area: Mapped[float | None] = mapped_column(Float)
    permitted_use_text: Mapped[str | None] = mapped_column(Text)
    start_price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    final_price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))  # цена по итогам торгов
    price_is_annual: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))  # для аренды: годовая плата
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    auction_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    last_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    url: Mapped[str] = mapped_column(Text)  # карточка лота на torgi.gov.ru
    raw_lot: Mapped[dict | None] = mapped_column(JSONB)  # архивная копия исходных данных


# =====================================================================
# Модерация спорных случаев
# =====================================================================


class Review(Base):
    """Спорный случай. Пока статус «pending», объект на сайте с пометкой «Спорное»
    (пометка не хранится в property — она выводится из этой таблицы)."""

    __tablename__ = "review"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[ReviewKind] = mapped_column(pg_enum(ReviewKind, "review_kind"))
    # Объект, опубликованный как «Спорное», — это объект объявления (listing.property_id).
    # Отдельно его не храним: иначе «объявление → объект» дублировалось бы (НФБК).
    listing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("listing.id"), index=True)
    candidate_property_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("property.id"))  # с чем возможно склеить
    candidate_cadastral_number: Mapped[str | None] = mapped_column(ForeignKey("cadastral_object.number"))
    score: Mapped[float] = mapped_column(Float)
    status: Mapped[ReviewStatus] = mapped_column(pg_enum(ReviewStatus, "review_status"), default=ReviewStatus.PENDING, server_default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    matched_rules: Mapped[list[ReviewRule]] = relationship(cascade="all, delete-orphan")


class ReviewRule(Base):
    """Какие правила склейки сработали в спорном случае и с каким баллом."""

    __tablename__ = "review_rule"

    review_id: Mapped[int] = mapped_column(ForeignKey("review.id", ondelete="CASCADE"), primary_key=True)
    rule_code: Mapped[str] = mapped_column(String(64), primary_key=True)
    score: Mapped[float] = mapped_column(Float)


# =====================================================================
# Пользователи
# =====================================================================


class User(Base):
    __tablename__ = "app_user"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    email_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    role: Mapped[Role] = mapped_column(pg_enum(Role, "role"), default=Role.APPRAISER, server_default="appraiser")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# =====================================================================
# Представления (VIEW): вычисляемые значения вместо дублирования
# =====================================================================

VIEWS_SQL = """
-- Текущее состояние объявления: статус и последняя цена вычисляются, а не хранятся.
CREATE OR REPLACE VIEW listing_current AS
SELECT
    l.*,
    CASE WHEN l.removed_at IS NULL THEN 'active' ELSE 'archived' END AS status,
    last.price AS current_price,
    first.price AS first_price,
    EXTRACT(DAY FROM COALESCE(l.removed_at, l.last_seen_at) - l.first_seen_at)::int AS exposure_days
FROM listing l
LEFT JOIN LATERAL (
    SELECT price FROM listing_snapshot s WHERE s.listing_id = l.id ORDER BY captured_at DESC LIMIT 1
) last ON TRUE
LEFT JOIN LATERAL (
    SELECT price FROM listing_snapshot s WHERE s.listing_id = l.id ORDER BY captured_at ASC LIMIT 1
) first ON TRUE;

-- Пометка «Спорное»: есть непроверенный спорный случай по объекту объявления.
CREATE OR REPLACE VIEW property_disputed AS
SELECT DISTINCT l.property_id
FROM review r JOIN listing l ON l.id = r.listing_id
WHERE r.status = 'pending' AND l.property_id IS NOT NULL;

-- Период сделки Росреестра в датах — для фильтра «период».
CREATE OR REPLACE VIEW rosreestr_deal_period AS
SELECT
    d.*,
    (d.period_start + CASE d.period_precision
        WHEN 'quarter' THEN INTERVAL '3 months'
        WHEN 'month' THEN INTERVAL '1 month'
        ELSE INTERVAL '1 day' END - INTERVAL '1 day')::date AS period_end
FROM rosreestr_deal d;

-- Сделка и снятое объявление того же объекта, ближайшее по времени к кварталу сделки.
CREATE OR REPLACE VIEW deal_with_listing AS
SELECT
    m.deal_id, m.property_id, m.confidence, m.method,
    (SELECT l.id FROM listing l
     WHERE l.property_id = m.property_id AND l.removed_at IS NOT NULL
     ORDER BY abs(EXTRACT(EPOCH FROM l.removed_at - d.period_start))
     LIMIT 1) AS listing_id
FROM deal_match m JOIN rosreestr_deal d ON d.id = m.deal_id;

-- Статус записи в «Архиве»: что известно о судьбе снятого объявления.
-- Порядок важен: подтверждённая сделка важнее перевыставления.
--   deal_rosreestr — к объекту привязана сделка Росреестра в окне вокруг даты снятия
--   deal_torgi     — по кадастровому номеру объекта прошли успешные торги
--   relisted       — объект снова продаётся (новое объявление или живое на другой площадке)
--   not_confirmed  — подтверждения нет (или Росреестр ещё не опубликовал квартал)
-- Окно: квартал сделки начинается не раньше чем за 3 месяца до снятия
-- и не позже чем через 9 месяцев после него.
CREATE OR REPLACE VIEW listing_archive_status AS
SELECT
    l.id AS listing_id,
    l.property_id,
    l.removed_at,
    CASE
        WHEN EXISTS (
            SELECT 1 FROM deal_match m JOIN rosreestr_deal d ON d.id = m.deal_id
            WHERE m.property_id = l.property_id
              AND d.period_start
                  BETWEEN (l.removed_at - INTERVAL '3 months')::date AND (l.removed_at + INTERVAL '9 months')::date
        ) THEN 'deal_rosreestr'
        WHEN EXISTS (
            SELECT 1 FROM property_cadastral pc
            JOIN torgi_lot t ON t.cadastral_number = pc.cadastral_number
            JOIN torgi_status ts ON ts.code = t.status AND ts.is_success
            WHERE pc.property_id = l.property_id
              AND t.auction_at BETWEEN l.removed_at - INTERVAL '3 months' AND l.removed_at + INTERVAL '9 months'
        ) THEN 'deal_torgi'
        WHEN EXISTS (
            SELECT 1 FROM listing o
            WHERE o.property_id = l.property_id AND o.id <> l.id
              AND (o.removed_at IS NULL OR o.first_seen_at > l.removed_at)
        ) THEN 'relisted'
        ELSE 'not_confirmed'
    END AS archive_status
FROM listing l
WHERE l.removed_at IS NOT NULL;
"""

# Подписи статусов архива для сайта.
ARCHIVE_STATUS_TITLES = {
    "deal_rosreestr": "Сделка подтверждена (Росреестр)",
    "deal_torgi": "Сделка подтверждена (торги)",
    "relisted": "Перевыставлено",
    "not_confirmed": "Снято, сделка не подтверждена",
}
