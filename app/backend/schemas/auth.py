"""Auth request and response models, moved without rule changes."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from .responses import ContractResponse


class AuthStatusResponse(ContractResponse):
    bootstrapped: bool


class BootstrapResponse(ContractResponse):
    username: str
    created: bool


class AuthIdentity(ContractResponse):
    id: int
    username: str
    roles: list[str]
    permissions: list[str]


class CurrentUserResponse(AuthIdentity):
    expires_at: datetime | None


class AuthSessionResponse(ContractResponse):
    access_token: str
    token_type: Literal["bearer"]
    user: AuthIdentity
    expires_at: datetime | None
    desktop_ticket: str = None


class CreatedUserResponse(ContractResponse):
    id: int
    username: str
    enabled: bool
    role_ids: list[int]


class ListedUserResponse(ContractResponse):
    id: int
    username: str
    built_in: bool = False
    enabled: Literal[0, 1]
    role_ids: list[int]
    roles: list[str]
    created_at: str
    updated_at: str


class AccountUpdateResponse(ContractResponse):
    id: int
    updated: bool


class CreatedRoleResponse(ContractResponse):
    id: int
    name: str
    permission_keys: list[str]


class ListedRoleResponse(CreatedRoleResponse):
    description: str
    built_in: bool


class BootstrapRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=200)


class LoginRequest(BootstrapRequest):
    password: str = Field(min_length=8, max_length=200, repr=False)
    remember_desktop: bool = False


class ResumeRequest(BaseModel):
    desktop_ticket: str = Field(min_length=1, max_length=4096, repr=False)


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=200)
    role_ids: list[int] = Field(default_factory=list)


class UserUpdate(BaseModel):
    enabled: bool | None = None
    role_ids: list[int] | None = None


class UserPasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=200, repr=False)


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""
    permission_keys: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    description: str | None = None
    permission_keys: list[str] | None = None
