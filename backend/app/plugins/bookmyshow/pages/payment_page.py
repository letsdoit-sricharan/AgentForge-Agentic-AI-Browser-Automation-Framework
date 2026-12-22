from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List

from app.plugin_framework.pages import BasePage
from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)


class PaymentPage(BasePage):
    """
    Page object for the BookMyShow Payment Options page.
    """

    async def select_scan_qr_payment(self) -> bool:
        """
        Locates and clicks the 'Scan QR code' option.
        Waits for the QR screen to appear.
        """
        logger.debug("select_scan_qr_payment: locating Scan QR option...")
        for attempt in range(5):
            try:
                result = await self.page.js_bridge.evaluate("""
                () => {
                    const elements = Array.from(document.querySelectorAll('div, li, button, span, a, p'));
                    for (let el of elements) {
                        const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (text === 'scan qr code' || text === 'scan qr' || text.includes('generate qr')) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                let clickable = el;
                                while (clickable && clickable !== document.body) {
                                    const style = window.getComputedStyle(clickable);
                                    if (style.cursor === 'pointer' || clickable.tagName === 'LI' || clickable.tagName === 'BUTTON') {
                                        clickable.click();
                                        return { clicked: true, text: text };
                                    }
                                    clickable = clickable.parentElement;
                                }
                                el.click();
                                return { clicked: true, text: text };
                            }
                        }
                    }
                    return { clicked: false };
                }
                """)
                if result and result.get("clicked"):
                    logger.info(f"select_scan_qr_payment: Clicked '{result.get('text')}' (attempt {attempt + 1})")
                    return await self._wait_for_qr_container()
            except Exception as e:
                logger.debug(f"select_scan_qr_payment: Error clicking Scan QR: {e}")

            await asyncio.sleep(0.5)

        return False

    async def _wait_for_qr_container(self) -> bool:
        """Waits for QR container to render."""
        logger.debug("_wait_for_qr_container: waiting for QR to appear...")
        for _ in range(15):
            try:
                is_visible = await self.page.js_bridge.evaluate("""
                () => {
                    // Look for image/canvas with 'qr' in class/id/src
                    const qrs = Array.from(document.querySelectorAll('img, canvas, svg'));
                    for (let el of qrs) {
                        const id = (el.id || '').toLowerCase();
                        const cls = (el.className || '').toString().toLowerCase();
                        const src = (el.src || '').toLowerCase();
                        if (id.includes('qr') || cls.includes('qr') || src.includes('qr')) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 50 && rect.height > 50) return true;
                        }
                    }
                    
                    // Look for text indicating QR payment screen
                    const text = document.body.innerText.toLowerCase();
                    if (text.includes('scan this qr') || text.includes('scan to pay') || text.includes('time remaining')) {
                        return true;
                    }
                    return false;
                }
                """)
                if is_visible:
                    return True
            except BROWSER_ERRORS as exc:
                logger.debug("_wait_for_qr_container: optional step skipped: %s", exc)
            await asyncio.sleep(1)
        return False

    async def capture_payment_qr(self) -> dict:
        """
        Extracts QR image, amount, and expiry from the page.
        """
        logger.debug("capture_payment_qr: extracting QR data...")
        
        qr_data = await self.page.js_bridge.evaluate("""
        () => {
            let qr_image = null;
            
            // 1. Try img first
            const imgs = Array.from(document.querySelectorAll('img'));
            for (let img of imgs) {
                const src = (img.src || '').toLowerCase();
                const alt = (img.alt || '').toLowerCase();
                const cls = (img.className || '').toString().toLowerCase();
                if ((src.includes('base64') && src.includes('image')) && (src.includes('qr') || alt.includes('qr') || cls.includes('qr'))) {
                    qr_image = img.src;
                    break;
                }
            }
            
            // 2. Try canvas
            if (!qr_image) {
                const canvases = Array.from(document.querySelectorAll('canvas'));
                for (let canvas of canvases) {
                    const id = (canvas.id || '').toLowerCase();
                    const cls = (canvas.className || '').toString().toLowerCase();
                    if (id.includes('qr') || cls.includes('qr') || canvases.length === 1) { 
                        try {
                            qr_image = canvas.toDataURL('image/png');
                            break;
                        } catch(e) {}
                    }
                }
            }
            
            // 3. Try SVG
            if (!qr_image) {
                const svgs = Array.from(document.querySelectorAll('svg'));
                for (let svg of svgs) {
                    const html = svg.outerHTML.toLowerCase();
                    if (html.includes('qr') || svgs.length === 1) {
                        try {
                            const xml = new XMLSerializer().serializeToString(svg);
                            const svg64 = btoa(xml);
                            qr_image = 'data:image/svg+xml;base64,' + svg64;
                            break;
                        } catch(e) {}
                    }
                }
            }
            
            // 4. Try to convert any matching image by drawing to canvas
            if (!qr_image) {
                for (let img of imgs) {
                    const src = (img.src || '').toLowerCase();
                    const alt = (img.alt || '').toLowerCase();
                    if (src.includes('qr') || alt.includes('qr')) {
                        try {
                            const canvas = document.createElement('canvas');
                            canvas.width = img.naturalWidth || img.width || 200;
                            canvas.height = img.naturalHeight || img.height || 200;
                            const ctx = canvas.getContext('2d');
                            ctx.drawImage(img, 0, 0);
                            qr_image = canvas.toDataURL('image/png');
                            break;
                        } catch (e) {}
                    }
                }
            }
            
            let amount = null;
            let expires_in = null;
            
            // Extract amount and expiry
            const textNodes = Array.from(document.querySelectorAll('div, span, p, h1, h2, h3, h4'));
            for (let el of textNodes) {
                const text = (el.innerText || el.textContent || '').trim();
                
                // Match amount (e.g. ₹ 500, Rs. 500, 500)
                const amtMatch = text.match(/(?:₹|rs\\.?|inr)\\s*([0-9,]+\\.?[0-9]*)/i);
                if (amtMatch && !amount) {
                    amount = parseFloat(amtMatch[1].replace(/,/g, ''));
                }
                
                // Match expiry (e.g. 04:55)
                const timeMatch = text.match(/(\\d{2}):(\\d{2})/);
                if (timeMatch && (text.toLowerCase().includes('time') || text.toLowerCase().includes('rem'))) {
                    expires_in = parseInt(timeMatch[1]) * 60 + parseInt(timeMatch[2]);
                } else if (timeMatch && !expires_in) {
                    expires_in = parseInt(timeMatch[1]) * 60 + parseInt(timeMatch[2]);
                }
            }
            
            return {
                qr_image: qr_image,
                amount: amount,
                expires_in: expires_in
            };
        }
        """)
        
        return {
            "qr_image": qr_data.get("qr_image") if qr_data else None,
            "amount": qr_data.get("amount") if qr_data else None,
            "expires_in": qr_data.get("expires_in") if qr_data else None
        }


    async def wait_for_payment_options(self) -> bool:
        """
        Wait for the payment options page to load.
        """
        logger.debug("wait_for_payment_options: verifying page...")
        for _attempt in range(10):
            try:
                is_ready = await self.page.js_bridge.evaluate("""
                () => {
                    const text = document.body.innerText.toLowerCase();
                    return text.includes('upi') || text.includes('credit') || text.includes('payment options');
                }
                """)
                if is_ready:
                    return True
            except Exception as e:
                logger.debug(f"wait_for_payment_options: Error checking page state: {e}")

            await asyncio.sleep(0.5)

        logger.debug("wait_for_payment_options: Payment page not detected.")
        return False

    async def select_pay_by_upi_app(self) -> bool:
        """
        Clicks the 'Pay by any UPI App' tab.
        """
        logger.debug("select_pay_by_upi_app: locating UPI options...")
        for attempt in range(5):
            try:
                result = await self.page.js_bridge.evaluate("""
                () => {
                    const elements = Array.from(document.querySelectorAll('div, li, button, span, a'));
                    for (let el of elements) {
                        const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (text === 'pay by any upi app' || text === 'upi' || text === 'bhim upi') {
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                let clickable = el;
                                while (clickable && clickable !== document.body) {
                                    const style = window.getComputedStyle(clickable);
                                    if (style.cursor === 'pointer' || clickable.tagName === 'LI' || clickable.tagName === 'BUTTON') {
                                        clickable.click();
                                        return { clicked: true, text: text };
                                    }
                                    clickable = clickable.parentElement;
                                }
                                el.click();
                                return { clicked: true, text: text };
                            }
                        }
                    }
                    return { clicked: false };
                }
                """)
                if result and result.get("clicked"):
                    logger.info(f"select_pay_by_upi_app: Expanded '{result.get('text')}' (attempt {attempt + 1})")
                    await asyncio.sleep(1) # wait for animation
                    return True
            except Exception as e:
                logger.debug(f"select_pay_by_upi_app: Error clicking UPI section: {e}")

            await asyncio.sleep(0.5)

        return False

    async def discover_upi_apps(self) -> List[Dict[str, Any]]:
        """
        Scans the DOM for available UPI apps (PhonePe, GPay, Paytm, etc.).
        """
        logger.debug("discover_upi_apps: scanning for apps...")
        try:
            apps = await self.page.js_bridge.evaluate("""
            () => {
                const knownApps = ['phonepe', 'google pay', 'gpay', 'paytm', 'bhim', 'amazon pay', 'cred'];
                const found = [];
                const elements = Array.from(document.querySelectorAll('div, li, button, span, img, svg'));
                
                for (let el of elements) {
                    let text = (el.innerText || el.textContent || '').trim().toLowerCase();
                    if (text.length > 50) continue; // Skip large containers
                    
                    if (!text) {
                        if (el.tagName.toLowerCase() === 'img') text = (el.alt || el.src || '').toLowerCase();
                        if (el.tagName.toLowerCase() === 'svg') text = (el.innerHTML || '').toLowerCase();
                    }
                    
                    if (text && knownApps.some(app => text.includes(app))) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0) {
                            const matchedApp = knownApps.find(app => text.includes(app));
                            if (matchedApp && !found.some(f => f.name.includes(matchedApp))) {
                                found.push({
                                    name: matchedApp,
                                    visibility: true,
                                    selector_hint: el.tagName.toLowerCase()
                                });
                            }
                        }
                    }
                }
                return found;
            }
            """)
            return apps if apps else []
        except Exception as e:
            logger.error(f"discover_upi_apps: Error discovering apps: {e}")
            return []

    async def select_phonepe(self) -> bool:
        """
        Locates and clicks the PhonePe option, or enters a PhonePe VPA.
        """
        vpa = self.context.input_data.get("vpa", "agentforge@ybl")
        logger.debug(f"select_phonepe: locating PhonePe option (VPA: {vpa})...")
        for attempt in range(5):
            try:
                js_code = """
                () => {
                    const elements = Array.from(document.querySelectorAll('div, li, button, span, img, svg'));
                    for (let el of elements) {
                        let text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (text.length > 50) continue;
                        
                        if (!text) {
                            if (el.tagName.toLowerCase() === 'img') text = (el.alt || el.src || '').toLowerCase();
                            if (el.tagName.toLowerCase() === 'svg') text = (el.innerHTML || '').toLowerCase();
                        }
                        
                        if (text.includes('phonepe')) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                let clickable = el;
                                while (clickable && clickable !== document.body) {
                                    const style = window.getComputedStyle(clickable);
                                    if (style.cursor === 'pointer' || clickable.tagName.toLowerCase() === 'button' || clickable.tagName.toLowerCase() === 'li') {
                                        clickable.click();
                                        return { clicked: true, text: text };
                                    }
                                    clickable = clickable.parentElement;
                                }
                                el.click();
                                return { clicked: true, text: text };
                            }
                        }
                    }
                    
                    // Fallback: If no direct button is found, try to enter VPA
                    const inputs = Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])'));
                    let targetInput = null;
                    for (let inp of inputs) {
                        const ph = (inp.placeholder || '').toLowerCase();
                        const id = (inp.id || '').toLowerCase();
                        if (ph.includes('upi') || id.includes('upi') || ph.includes('vpa')) {
                            targetInput = inp;
                            break;
                        }
                    }
                    if (!targetInput) {
                        for (let inp of inputs) {
                            const rect = inp.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                targetInput = inp;
                                break;
                            }
                        }
                    }
                    
                    if (!targetInput) {
                        // Input not visible, try to click the toggle
                        const toggleElements = Array.from(document.querySelectorAll('div, span, button, a, p, label'));
                        let textChecked = [];
                        for (let el of toggleElements) {
                            const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                            if (text.length > 5 && text.length < 50) textChecked.push(text);
                            if (text.includes('registered upi id') || text.includes('pay by upi id') || text.includes('add upi') || text.includes('enter upi')) {
                                const rect = el.getBoundingClientRect();
                                if (rect.width > 0 && rect.height > 0) {
                                    el.click();
                                    // Return coordinates so we can click below it to focus the input (in case it's in an iframe)
                                    return { 
                                        clicked: false, 
                                        text: 'toggled vpa input', 
                                        focus_fallback: true,
                                        x: rect.x + rect.width / 2,
                                        y: rect.y + rect.height + 40
                                    };
                                }
                            }
                        }
                        return { clicked: false, text: 'no input or toggle found' };
                    }
                    
                    // Input is found, fill it
                    const nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
                    nativeInputValueSetter.call(targetInput, '__VPA_PLACEHOLDER__');
                    targetInput.dispatchEvent(new Event('input', { bubbles: true }));
                    targetInput.dispatchEvent(new Event('change', { bubbles: true }));
                    
                    // Click the pay button next to it
                    const buttons = Array.from(document.querySelectorAll('button, div[role="button"], a'));
                    for (let btn of buttons) {
                        const btnText = (btn.innerText || btn.textContent || '').toLowerCase();
                        const rect = btn.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0 && (btnText === 'pay' || btnText.includes('make payment') || btnText.includes('proceed') || btnText.includes('verify'))) {
                            btn.click();
                            return { clicked: true, text: 'VPA entered' };
                        }
                    }
                    
                    return { clicked: false, text: 'input filled but no pay button found', try_enter: true };
                }
                """.replace('__VPA_PLACEHOLDER__', vpa)
                result = await self.page.js_bridge.evaluate(js_code)
                if result and result.get("clicked"):
                    logger.info(f"select_phonepe: Clicked PhonePe / Entered VPA (attempt {attempt + 1})")
                    return True
                elif result and result.get("try_enter"):
                    logger.info("select_phonepe: Input filled, pressing Enter as fallback.")
                    await self.page.press_key("Enter")
                    return True
                elif result and result.get("focus_fallback"):
                    x, y = result.get("x"), result.get("y")
                    logger.info(f"select_phonepe: Using focus fallback at ({x}, {y})")
                    await asyncio.sleep(1) # wait for iframe to render
                    await self.page.mouse_click(x, y)
                    await asyncio.sleep(0.5)
                    await self.page.type_text(vpa)
                    await asyncio.sleep(0.5)
                    await self.page.press_key("Enter")
                    # Try clicking enter twice just in case the first one submitted a dropdown
                    await asyncio.sleep(0.5)
                    await self.page.press_key("Enter")
                    return True
                else:
                    if result:
                        logger.debug(f"select_phonepe: evaluate result (attempt {attempt + 1}): {result}")
            except Exception as e:
                logger.debug(f"select_phonepe: Error clicking PhonePe: {e}")

            await asyncio.sleep(0.5)

        return False

    async def verify_payment_handoff(self) -> bool:
        """
        Verifies that BookMyShow has initiated the payment handoff to PhonePe.
        """
        logger.debug("verify_payment_handoff: waiting for handoff state...")
        for _attempt in range(15):
            try:
                url = self.page.url
                if "intent://" in url or "phonepe://" in url or "upi://" in url:
                    logger.debug("verify_payment_handoff: Detected UPI deep link in URL.")
                    return True

                is_handoff = await self.page.js_bridge.evaluate("""
                () => {
                    const text = document.body.innerText.toLowerCase();
                    if (
                        text.includes('open phonepe') || 
                        text.includes('scan qr') || 
                        text.includes('approve payment') || 
                        text.includes('complete payment on') ||
                        text.includes('waiting for payment')
                    ) {
                        return true;
                    }
                    
                    const images = Array.from(document.querySelectorAll('img, canvas'));
                    for (let img of images) {
                        if (img.alt && img.alt.toLowerCase().includes('qr')) return true;
                        if (img.src && img.src.toLowerCase().includes('qr')) return true;
                    }
                    
                    return false;
                }
                """)
                if is_handoff:
                    logger.debug("verify_payment_handoff: Detected payment handoff indicator in DOM.")
                    return True
            except Exception as e:
                logger.debug(f"verify_payment_handoff: Error checking state: {e}")

            await asyncio.sleep(1)

        logger.debug("verify_payment_handoff: Payment handoff not detected after timeout.")
        return False

    async def wait_for_payment_completion(self, timeout_mins: int = 5) -> str:
        """
        Polls the DOM and URL to determine the outcome of the payment.
        Returns one of: 'SUCCESS', 'FAILED', 'CANCELLED', 'TIMEOUT'.
        """
        logger.info(f"wait_for_payment_completion: Monitoring payment state (timeout: {timeout_mins}m)...")
        start_time = asyncio.get_event_loop().time()
        timeout_seconds = timeout_mins * 60

        while (asyncio.get_event_loop().time() - start_time) < timeout_seconds:
            if await self.detect_payment_success():
                return "SUCCESS"
            
            if await self.detect_payment_cancelled():
                return "CANCELLED"
                
            if await self.detect_payment_failure():
                return "FAILED"

            await asyncio.sleep(2) # poll every 2 seconds

        logger.warning("wait_for_payment_completion: Payment monitor timed out.")
        return "TIMEOUT"

    async def detect_payment_success(self) -> bool:
        """
        Detects if the payment was successful.
        """
        try:
            url = self.page.url.lower()
            if "booking-success" in url or "confirmation" in url or "ticket" in url:
                return True

            is_success = await self.page.js_bridge.evaluate("""
            () => {
                const text = document.body.innerText.toLowerCase();
                return text.includes('booking successful') || 
                       text.includes('payment successful') || 
                       text.includes('enjoy the show');
            }
            """)
            return is_success
        except Exception:
            return False

    async def detect_payment_failure(self) -> bool:
        """
        Detects if the payment failed.
        """
        try:
            is_failure = await self.page.js_bridge.evaluate("""
            () => {
                const text = document.body.innerText.toLowerCase();
                return text.includes('transaction failed') || 
                       text.includes('payment failed') || 
                       text.includes('try again');
            }
            """)
            return is_failure
        except Exception:
            return False

    async def detect_payment_cancelled(self) -> bool:
        """
        Detects if the user cancelled the payment.
        """
        try:
            is_cancelled = await self.page.js_bridge.evaluate("""
            () => {
                const text = document.body.innerText.toLowerCase();
                return text.includes('transaction cancelled') || 
                       text.includes('payment cancelled') || 
                       text.includes('payment aborted');
            }
            """)
            return is_cancelled
        except Exception:
            return False
