from pydantic import BaseModel, Field

class BookingSummary(BaseModel):
    """
    Data model representing the exact booking breakdown extracted from the BookMyShow Order Summary page.
    """
    movie: str = Field(..., description="Name of the movie")
    date: str = Field(..., description="Date of the show")
    showtime: str = Field(..., description="Time of the show")
    theatre: str = Field(..., description="Name of the theatre")
    screen: str = Field(..., description="Screen or audi name/number, if available")
    seat_numbers: str = Field(..., description="Comma-separated or formatted string of selected seats")
    ticket_count: str = Field(..., description="Number of tickets booked")
    ticket_price: str = Field(..., description="Total base ticket price (e.g. Rs. 500.00)")
    convenience_fee: str = Field(..., description="Convenience fees applied (e.g. Rs. 70.80)")
    grand_total: str = Field(..., description="Final amount to be paid (e.g. Rs. 570.80)")
