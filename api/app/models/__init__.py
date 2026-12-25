"""Database tables. Generic SQL types (JSON, String) keep the schema portable between Postgres and SQLite."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(120), default="")
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    profile: Mapped["Profile"] = relationship(back_populates="user", uselist=False, lazy="joined")


class Profile(Base):
    __tablename__ = "profiles"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    address_text: Mapped[str] = mapped_column(String(500), default="")
    city: Mapped[str] = mapped_column(String(60), default="Bengaluru")
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    diet: Mapped[str] = mapped_column(String(16), default="nonveg")  # veg | jain | eggetarian | nonveg
    allergens: Mapped[list[str]] = mapped_column(JSON, default=list)
    default_budget: Mapped[int] = mapped_column(Integer, default=1000)

    user: Mapped[User] = relationship(back_populates="profile")


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    city: Mapped[str] = mapped_column(String(60), index=True)
    cuisine: Mapped[str] = mapped_column(String(60), index=True)
    description: Mapped[str] = mapped_column(Text)  # sanitized text, safe to show to models
    raw_description: Mapped[str] = mapped_column(Text)  # original text, never sent to the LLM
    description_flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    rating: Mapped[float] = mapped_column(Float)
    open_hours: Mapped[str] = mapped_column(String(20))
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    price_band: Mapped[int] = mapped_column(Integer)
    median_prep: Mapped[int] = mapped_column(Integer, default=20)

    dishes: Mapped[list["Dish"]] = relationship(back_populates="restaurant", lazy="raise")


class Dish(Base):
    __tablename__ = "dishes"

    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    veg_type: Mapped[str] = mapped_column(String(8))  # veg | egg | nonveg
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(Integer)
    allergens: Mapped[list[str]] = mapped_column(JSON, default=list)
    price: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(Integer)
    rating: Mapped[float] = mapped_column(Float)

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes", lazy="joined")


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (UniqueConstraint("user_id", "dish_id", name="uq_cart_user_dish"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    dish: Mapped[Dish] = relationship(lazy="joined")


class OrderConfirmation(Base):
    """Server-side record behind a preview_order confirmation id. place_order only accepts ids found here."""

    __tablename__ = "order_confirmations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(64), default="cart")  # "cart" or "group:<id>"
    restaurant_id: Mapped[str] = mapped_column(String(8))
    items: Mapped[list[dict]] = mapped_column(JSON)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    cart_hash: Mapped[str] = mapped_column(String(64))
    requires_ack: Mapped[bool] = mapped_column(Boolean, default=False)
    ack_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    confirmation_id: Mapped[str] = mapped_column(String(64), unique=True)
    group_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    items: Mapped[list[dict]] = mapped_column(JSON)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer)
    address_text: Mapped[str] = mapped_column(String(500))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="PLACED")
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    restaurant: Mapped[Restaurant] = relationship(lazy="joined")


class GroupCart(Base):
    __tablename__ = "group_carts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    share_code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    host_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    status: Mapped[str] = mapped_column(String(16), default="OPEN")  # OPEN | ORDERED | CLOSED
    order_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    restaurant: Mapped[Restaurant] = relationship(lazy="joined")
    items: Mapped[list["GroupItem"]] = relationship(lazy="selectin", cascade="all, delete-orphan")


class GroupItem(Base):
    __tablename__ = "group_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("group_carts.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    member_name: Mapped[str] = mapped_column(String(120))
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)

    dish: Mapped[Dish] = relationship(lazy="joined")


class ChatThread(Base):
    """One conversation with Genie, as the history view shows it. Genie's own working memory for the same
    conversation is a LangGraph checkpoint keyed `<user_id>:<thread_id>` (see app.agent.checkpointing)."""

    __tablename__ = "chat_threads"
    __table_args__ = (
        UniqueConstraint("user_id", "thread_id", name="uq_chat_threads_user_thread"),
        Index("ix_chat_threads_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    thread_id: Mapped[str] = mapped_column(String(64))  # the id clients use; unique per user, not globally
    title: Mapped[str] = mapped_column(String(120), default="")
    snippet: Mapped[str] = mapped_column(String(200), default="")  # the latest message, for the list view
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (UniqueConstraint("thread_pk", "seq", name="uq_chat_messages_thread_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_pk: Mapped[int] = mapped_column(ForeignKey("chat_threads.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)  # 1-based position within the thread
    role: Mapped[str] = mapped_column(String(12))  # user | assistant
    text: Mapped[str] = mapped_column(Text, default="")
    events: Mapped[list[dict]] = mapped_column(JSON, default=list)  # compact tool trace, preview, order
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # usage, latency, awaiting_* flags, error
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
