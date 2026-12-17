from pydantic import BaseModel, EmailStr

from app.schemas.user import UserResponse


class LoginRequest(BaseModel):
    """Credentials required to log in."""

    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    """JWT access token and authenticated user profile returned on login."""

    access_token: str
    token_type: str = "bearer"
    user: UserResponse
