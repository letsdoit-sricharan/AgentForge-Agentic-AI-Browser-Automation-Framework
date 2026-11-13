from dataclasses import dataclass
from typing import Optional


@dataclass
class Ticket:
    """
    Represents a successfully booked ticket from BookMyShow.
    """
    movie: str
    theatre: str
    city: str
    date: str
    time: str
    seats: str
    booking_id: str
    payment_status: str
    qr_available: bool
    download_path: Optional[str] = None
