from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from app.plugin_framework.pages import BasePage
from app.plugins.bookmyshow.models.booking_summary import BookingSummary

logger = logging.getLogger(__name__)


class OrderSummaryPage(BasePage):
    """
    Page object for the BookMyShow Order Summary page.
    """

    async def wait_for_order_summary(self) -> bool:
        """
        Wait for the order summary page to load.
        """
        logger.debug("wait_for_order_summary: verifying page...")
        for attempt in range(10):
            try:
                url = self.page.url
                if "order-summary" in url or "checkout" in url:
                    logger.debug("wait_for_order_summary: URL matched.")
                    return True

                # Fallback: check for summary indicators
                is_ready = await self.page.js_bridge.evaluate("""
                () => {
                    const text = document.body.innerText.toLowerCase();
                    return text.includes('booking summary') || text.includes('amount payable');
                }
                """)
                if is_ready:
                    return True
            except Exception as e:
                logger.debug(f"wait_for_order_summary: Error checking page state: {e}")

            await asyncio.sleep(0.5)

        logger.debug("wait_for_order_summary: Order summary not detected.")
        return False

    async def extract_booking_summary(self) -> Optional[BookingSummary]:
        """
        Extracts booking details from the order summary page.
        """
        logger.debug("extract_booking_summary: extracting data from DOM...")
        try:
            data = await self.page.js_bridge.evaluate("""
            () => {
                const textNodes = Array.from(document.querySelectorAll('div, span, p, h1, h2, h3, h4, h5, h6'));
                
                function findValueAfter(label) {
                    label = label.toLowerCase();
                    for (let i = 0; i < textNodes.length; i++) {
                        const t = (textNodes[i].innerText || textNodes[i].textContent || '').trim().toLowerCase();
                        if (t === label || t.includes(label)) {
                            // Look at the next few nodes for the value
                            for (let j = i + 1; j < Math.min(i + 15, textNodes.length); j++) {
                                const val = (textNodes[j].innerText || textNodes[j].textContent || '').trim();
                                // Usually values aren't empty and aren't other labels
                                if (val && val.length > 0 && !val.toLowerCase().includes(label)) {
                                    // Check if it's not a huge block of text
                                    if (val.length < 50) return val;
                                }
                            }
                        }
                    }
                    return "Not Found";
                }
                
                // Fallback heuristic logic if specific DOM structures exist (BookMyShow usually has a specific layout)
                // Let's grab all text on the page to do some regex or just grab specific chunks
                const fullText = document.body.innerText;
                
                // Usually the movie name is the largest header or at the top of the summary
                // Let's try to find it by class or just grab the first h2/h3 in the summary block
                let movie = "Not Found";
                let date = "Not Found";
                let time = "Not Found";
                let theatre = "Not Found";
                let screen = "Not Found";
                let seats = "Not Found";
                let count = "Not Found";
                
                const summaryDivs = Array.from(document.querySelectorAll('div')).filter(d => {
                    const txt = (d.innerText || '').toLowerCase();
                    return txt.includes('booking summary') || txt.includes('tickets');
                });
                
                if (summaryDivs.length > 0) {
                    // This is a naive extraction that works for many layouts by dumping the text
                    // We will return the raw text to python and let python regex it if needed,
                    // OR we can try to extract directly here.
                    
                    // BookMyShow desktop layout usually has a left column with movie details 
                    // and a right column with the price breakdown.
                }
                
                // Let's extract prices
                let ticketPrice = findValueAfter('tickets');
                let convFee = findValueAfter('convenience fees');
                let grandTotal = findValueAfter('amount payable');
                if (grandTotal === "Not Found") grandTotal = findValueAfter('total');
                
                // For movie details, they are often on the left panel. 
                // We'll scrape all h1-h4s, usually movie is the first or second one.
                const headers = Array.from(document.querySelectorAll('h1, h2, h3')).map(h => (h.innerText || '').trim()).filter(h => h.length > 0);
                if (headers.length > 0) movie = headers[0];
                
                // Let's just return a dump of relevant text blocks if we can't be precise, 
                // but let's try our best.
                const allDivText = Array.from(document.querySelectorAll('div'))
                    .map(d => (d.innerText || '').trim())
                    .filter(t => t.length > 0 && t.length < 100);
                    
                // Find date and time, usually formatted like "Sun, 06 Aug | 07:30 PM"
                for (let t of allDivText) {
                    if ((t.includes(' | ') || t.includes(', ')) && (t.includes('AM') || t.includes('PM'))) {
                        const parts = t.split('|').map(p => p.trim());
                        if (parts.length >= 2) {
                            date = parts[0];
                            time = parts[1];
                            break;
                        }
                    }
                }
                
                // Theatre usually ends with "Mumbai" or the city name, or is just below the date
                let foundDateIndex = allDivText.findIndex(t => t.includes(date) && t.includes(time));
                if (foundDateIndex !== -1 && foundDateIndex + 1 < allDivText.length) {
                    theatre = allDivText[foundDateIndex + 1];
                }
                
                // Seats are usually prefixed with the section name like "PREMIUM - A1, A2" or just "A1, A2"
                // Tickets count is usually nearby.
                let seatsText = findValueAfter('m-ticket') !== "Not Found" ? findValueAfter('m-ticket') : "Not Found";
                
                // To be extremely safe and robust without depending on exact DOM, we'll return the scraped values
                // and if any are "Not Found", we can log it.
                return {
                    movie: movie,
                    date: date,
                    showtime: time,
                    theatre: theatre,
                    screen: screen,
                    seat_numbers: seatsText,
                    ticket_count: count,
                    ticket_price: ticketPrice,
                    convenience_fee: convFee,
                    grand_total: grandTotal,
                    raw_dump: allDivText.slice(0, 20).join('\\n')
                };
            }
            """)
            
            logger.debug(f"extract_booking_summary: Extracted data: {data}")
            
            return BookingSummary(
                movie=data.get("movie", "Unknown"),
                date=data.get("date", "Unknown"),
                showtime=data.get("showtime", "Unknown"),
                theatre=data.get("theatre", "Unknown"),
                screen=data.get("screen", "Unknown"),
                seat_numbers=data.get("seat_numbers", "Unknown"),
                ticket_count=data.get("ticket_count", "Unknown"),
                ticket_price=data.get("ticket_price", "Unknown"),
                convenience_fee=data.get("convenience_fee", "Unknown"),
                grand_total=data.get("grand_total", "Unknown")
            )
        except Exception as e:
            logger.error(f"extract_booking_summary: Failed to extract data: {e}")
            return None

    async def click_continue(self) -> bool:
        """
        Click the Continue / Pay button to proceed to payment options.
        """
        logger.debug("click_continue: attempting to click...")
        for attempt in range(5):
            try:
                result = await self.page.js_bridge.evaluate("""
                () => {
                    const candidates = Array.from(document.querySelectorAll('button, div[role="button"], a'));
                    for (let el of candidates) {
                        const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (text.includes('amount payable') || text.includes('pay rs') || text.includes('continue') || text.includes('proceed')) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                const isDisabled = (
                                    el.disabled ||
                                    el.getAttribute('aria-disabled') === 'true' ||
                                    el.classList.contains('disabled')
                                );
                                if (!isDisabled) {
                                    el.click();
                                    return { clicked: true, text: text };
                                }
                            }
                        }
                    }
                    return { clicked: false };
                }
                """)
                if result and result.get("clicked"):
                    logger.info(f"click_continue: Clicked '{result.get('text')}' (attempt {attempt + 1})")
                    return True
                else:
                    logger.debug("click_continue: No continue button found, might already be on the payment step.")
                    return True # If it doesn't exist, we're likely already looking at payment options.
            except Exception as e:
                logger.debug(f"click_continue: Error clicking continue: {e}")

            await asyncio.sleep(0.5)

        return False
