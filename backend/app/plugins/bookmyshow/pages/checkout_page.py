from __future__ import annotations

import asyncio
import logging

from app.plugin_framework.pages import BasePage
from app.actions.element import FillAction

logger = logging.getLogger(__name__)


class CheckoutPage(BasePage):
    """
    Page object for the Checkout / Contact Details page on BookMyShow.
    """

    async def wait_for_terms_popup(self) -> bool:
        """
        Wait for a Terms & Conditions popup to appear.
        Returns True if detected, False otherwise.
        """
        logger.debug("wait_for_terms_popup: checking for terms popup...")
        # BookMyShow T&C popups can sometimes appear immediately or after a slight network delay
        for attempt in range(10):
            try:
                has_popup = await self.page.js_bridge.evaluate("""
                () => {
                    const textContent = (document.body.innerText || '').toLowerCase();
                    if (textContent.includes('terms & conditions') || 
                        textContent.includes('terms and conditions') ||
                        textContent.includes('cancellation policy')) {
                        
                        // Let's ensure there's a modal or some accept button
                        const candidates = Array.from(document.querySelectorAll('button, div[role="button"], a, span'));
                        for (let el of candidates) {
                            const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                            if (text === 'accept' || text === 'agree' || text === 'continue' || text === 'proceed' || text === 'i understand' || text === 'accept & continue') {
                                const rect = el.getBoundingClientRect();
                                if (rect.width > 0 && rect.height > 0) {
                                    return true;
                                }
                            }
                        }
                    }
                    return false;
                }
                """)
                if has_popup:
                    logger.debug("wait_for_terms_popup: Terms popup detected.")
                    return True
            except Exception as e:
                logger.debug(f"wait_for_terms_popup: Error checking state: {e}")
            await asyncio.sleep(0.5)

        logger.debug("wait_for_terms_popup: No terms popup detected after timeout.")
        return False

    async def accept_terms(self) -> bool:
        """
        Click the Accept/Agree button on the Terms & Conditions popup.
        """
        logger.debug("accept_terms: locating accept button...")
        for attempt in range(5):
            try:
                result = await self.page.js_bridge.evaluate("""
                () => {
                    const candidates = Array.from(document.querySelectorAll('button, div[role="button"], a, span'));
                    for (let el of candidates) {
                        const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (text === 'accept' || text === 'agree' || text === 'continue' || text === 'proceed' || text === 'i understand' || text === 'accept & continue' || text === 'ok') {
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
                    logger.info(f"accept_terms: Clicked '{result.get('text')}' (attempt {attempt + 1})")
                    return True
            except Exception as e:
                logger.debug(f"accept_terms: Error clicking accept: {e}")
            await asyncio.sleep(0.5)
        
        return False

    async def wait_for_contact_page(self) -> bool:
        """
        Wait for the contact details page/modal to be visible.
        """
        logger.debug("wait_for_contact_page: checking for contact fields...")
        for attempt in range(15):
            try:
                fields_ready = await self.page.js_bridge.evaluate("""
                () => {
                    const inputs = Array.from(document.querySelectorAll('input'));
                    const inputTypes = inputs.map(i => i.type || 'no-type');
                    
                    const emailField = document.querySelector('input[type="email"]') || document.querySelector('input[id*="email"]');
                    const phoneField = document.querySelector('input[type="tel"]') || document.querySelector('input[type="number"]') || document.querySelector('input[id*="phone"]') || document.querySelector('input[id*="mobile"]');
                    
                    if (emailField && phoneField) {
                        const rectEmail = emailField.getBoundingClientRect();
                        const rectPhone = phoneField.getBoundingClientRect();
                        if (rectEmail.width > 0 && rectPhone.width > 0) {
                            return { ready: true, debug: inputTypes };
                        }
                    }
                    return { ready: false, debug: inputTypes };
                }
                """)
                if fields_ready and fields_ready.get("ready"):
                    logger.debug("wait_for_contact_page: Contact fields are visible.")
                    return True
                else:
                    if attempt % 5 == 0 and fields_ready:
                        logger.debug(f"wait_for_contact_page: Inputs on page: {fields_ready.get('debug')}")
            except Exception as e:
                logger.debug(f"wait_for_contact_page: Error checking contact fields: {e}")
            await asyncio.sleep(0.5)
            
        logger.debug("wait_for_contact_page: Contact fields not found after timeout.")
        return False

    async def fill_contact_details(self, email: str, phone: str) -> bool:
        """
        Fill the email and phone number on the contact details page.
        """
        logger.debug(f"fill_contact_details: filling email='{email}' and phone='{phone}'")
        try:
            # We'll use JS to fill it reliably since the DOM might hide the inputs or use custom wrappers
            filled = await self.page.js_bridge.evaluate(f"""
            () => {{
                const emailField = document.querySelector('input[type="email"]') || document.querySelector('input[id*="email"]');
                const phoneField = document.querySelector('input[type="tel"]') || document.querySelector('input[type="number"]') || document.querySelector('input[id*="phone"]') || document.querySelector('input[id*="mobile"]');
                
                if (emailField && phoneField) {{
                    const nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
                    
                    nativeInputValueSetter.call(emailField, '{email}');
                    emailField.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    emailField.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    
                    nativeInputValueSetter.call(phoneField, '{phone}');
                    phoneField.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    phoneField.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    
                    return true;
                }}
                return false;
            }}
            """)
            
            if not filled:
                logger.error("fill_contact_details: Inputs not found via JS.")
                return False
                
            # Validation check
            validation = await self.page.js_bridge.evaluate(f"""
            () => {{
                const emailField = document.querySelector('input[type="email"]') || document.querySelector('input[id*="email"]');
                const phoneField = document.querySelector('input[type="tel"]') || document.querySelector('input[type="number"]') || document.querySelector('input[id*="phone"]') || document.querySelector('input[id*="mobile"]');
                if (emailField && phoneField) {{
                    return {{
                        email_value: emailField.value,
                        phone_value: phoneField.value
                    }};
                }}
                return null;
            }}
            """)
            if validation:
                if validation.get("email_value") == email and validation.get("phone_value") == phone:
                    logger.debug("fill_contact_details: Fields successfully validated.")
                    return True
                else:
                    logger.warning(f"fill_contact_details: Validation mismatch: {validation}")
            
        except Exception as e:
            logger.error(f"fill_contact_details: Failed to fill contact details: {e}")
            
        return False
        
    async def submit_contact_details(self) -> bool:
        """
        Click the Submit / Continue / Update Details button.
        """
        logger.debug("submit_contact_details: attempting to submit contact form...")
        for attempt in range(5):
            try:
                result = await self.page.js_bridge.evaluate("""
                () => {
                    const emailField = document.querySelector('input[type="email"]') || document.querySelector('input[id*="email"]');
                    if (!emailField) return { clicked: false };
                    
                    // The button is usually near the input or at the bottom of the modal.
                    const candidates = Array.from(document.querySelectorAll('button, div[role="button"], a'));
                    for (let el of candidates) {
                        const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (text.includes('continue') || text.includes('submit') || text.includes('update') || text.includes('pay') || text.includes('proceed')) {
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
                    const debugBtns = candidates.map(el => (el.innerText || el.textContent || '').trim().toLowerCase());
                    return { clicked: false, debug: debugBtns };
                }
                """)
                if result and result.get("clicked"):
                    logger.info(f"submit_contact_details: Clicked '{result.get('text')}' (attempt {attempt + 1})")
                    
                    # Verify successful navigation or closure of the modal
                    for _ in range(10):
                        await asyncio.sleep(0.5)
                        is_gone = await self.page.js_bridge.evaluate("""
                        () => {
                            const emailField = document.querySelector('input[type="email"]') || document.querySelector('input[id*="email"]');
                            if (!emailField) return true;
                            const rect = emailField.getBoundingClientRect();
                            return rect.width === 0 && rect.height === 0;
                        }
                        """)
                        if is_gone:
                            logger.debug("submit_contact_details: Contact modal/page successfully submitted.")
                            return True
                else:
                    if attempt == 0 and result:
                        logger.debug(f"submit_contact_details: Buttons found on page: {result.get('debug')}")
            except Exception as e:
                logger.debug(f"submit_contact_details: Error clicking submit: {e}")
                
            await asyncio.sleep(0.5)
            
        return False
