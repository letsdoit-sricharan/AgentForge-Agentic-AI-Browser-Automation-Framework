from __future__ import annotations

import asyncio
import logging
from typing import Dict, Any, Optional

from app.plugin_framework.pages import BasePage

logger = logging.getLogger(__name__)


class TicketPage(BasePage):
    """
    Page object for the BookMyShow Ticket / Booking Confirmation page.
    """

    async def wait_for_ticket_page(self) -> bool:
        """
        Wait for the ticket confirmation page to load.
        """
        logger.debug("wait_for_ticket_page: verifying page...")
        for attempt in range(10):
            try:
                is_ready = await self.page.js_bridge.evaluate("""
                () => {
                    const text = document.body.innerText.toLowerCase();
                    return text.includes('booking successful') || 
                           text.includes('your ticket') || 
                           text.includes('booking id');
                }
                """)
                if is_ready:
                    return True
            except Exception as e:
                logger.debug(f"wait_for_ticket_page: Error checking page state: {e}")

            await asyncio.sleep(1)

        logger.debug("wait_for_ticket_page: Ticket page not detected.")
        return False

    async def extract_ticket_details(self) -> Dict[str, Any]:
        """
        Extract ticket details from the DOM.
        Since we don't have the real BookMyShow success DOM locally,
        we use robust heuristics similar to OrderSummary.
        """
        logger.debug("extract_ticket_details: extracting data from DOM...")
        try:
            details = await self.page.js_bridge.evaluate("""
            () => {
                const data = {
                    movie: 'Not Found',
                    theatre: 'Not Found',
                    date: 'Not Found',
                    time: 'Not Found',
                    seats: 'Not Found',
                    booking_id: 'Not Found',
                    qr_available: false
                };
                
                // Helper to find text near a label
                const findNearLabel = (labels) => {
                    const elements = Array.from(document.querySelectorAll('div, span, p'));
                    for (let el of elements) {
                        const text = (el.innerText || el.textContent || '').trim();
                        if (labels.some(l => text.toLowerCase().includes(l))) {
                            // Try to find the actual value nearby
                            if (text.length < 50 && !labels.includes(text.toLowerCase())) {
                                return text;
                            }
                            // Check siblings or children
                            const parent = el.parentElement;
                            if (parent) {
                                const parentText = (parent.innerText || '').trim();
                                if (parentText.length > text.length && parentText.length < 100) {
                                    return parentText.replace(text, '').trim();
                                }
                            }
                        }
                    }
                    return 'Not Found';
                };

                // Try to find booking ID
                let bId = findNearLabel(['booking id', 'ticket id', 'confirmation id']);
                if (bId !== 'Not Found') data.booking_id = bId;

                // Try to find QR code
                const images = Array.from(document.querySelectorAll('img, canvas, svg'));
                for (let img of images) {
                    if (img.alt && img.alt.toLowerCase().includes('qr')) data.qr_available = true;
                    if (img.src && img.src.toLowerCase().includes('qr')) data.qr_available = true;
                }
                
                // Just dump the top large text elements for movie/theatre heuristics
                const headings = Array.from(document.querySelectorAll('h1, h2, h3, .movie-name, .venue-name, .date-time'));
                let dump = [];
                for (let h of headings) {
                    const t = (h.innerText || '').trim();
                    if (t) dump.push(t);
                }
                data.raw_dump = dump.join('\\n');
                
                // Extract from raw dump if we can't find explicitly
                if (dump.length > 0) {
                    data.movie = dump[0]; // Usually the first big heading
                }

                return data;
            }
            """)
            return details if details else {}
        except Exception as e:
            logger.error(f"extract_ticket_details: Error extracting data: {e}")
            return {}
