import asyncio
import json
from playwright.async_api import async_playwright

async def run_investigation():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--disable-blink-features=AutomationControlled"])
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page = await context.new_page()
        
        print("1. Loading homepage...")
        await page.goto("https://in.bookmyshow.com", timeout=60000)
        await page.wait_for_load_state("domcontentloaded")
        
        print("2. Selecting city Mumbai...")
        # Wait for city popup
        search_box = page.locator('input[placeholder="Search for your city"]')
        await search_box.wait_for(state="visible", timeout=15000)
        await search_box.fill("Mumbai")
        
        mumbai_result = page.locator('span:text-is("Mumbai")').first
        await mumbai_result.wait_for(state="visible")
        await mumbai_result.click(force=True)
        
        print("3. Waiting for SPA transition to /explore/home/mumbai...")
        for _ in range(20):
            if "/explore/home/" in page.url:
                break
            await asyncio.sleep(0.5)
            
        print("4. Waiting for DOM readiness...")
        for _ in range(20):
            state = await page.evaluate("() => document.readyState")
            if state == "complete":
                break
            await asyncio.sleep(0.5)
            
        search_btn = page.locator('span:has-text("Search for Movies")').first
        await search_btn.wait_for(state="visible", timeout=10000)
        
        print("5. Waiting for layout stability...")
        for _ in range(10):
            b1 = await search_btn.bounding_box()
            await asyncio.sleep(0.3)
            b2 = await search_btn.bounding_box()
            if b1 and b2 and b1 == b2:
                break
                
        print("\n--- STARTING INVESTIGATION ---")
        
        # 1 & 2 & 3. DOM Structure, ElementFromPoint, Event properties
        diag = await page.evaluate('''() => {
            const result = {};
            const searchSpans = Array.from(document.querySelectorAll('span')).filter(s => s.textContent.includes('Search for Movies'));
            
            result.multiple_spans = searchSpans.length;
            const target = searchSpans[0];
            
            if (!target) return { error: "No span found" };
            
            // Hierarchy
            let current = target;
            const hierarchy = [];
            while (current && current.tagName !== 'BODY' && hierarchy.length < 6) {
                hierarchy.push({
                    tag: current.tagName,
                    id: current.id,
                    className: current.className,
                    pointerEvents: window.getComputedStyle(current).pointerEvents,
                    zIndex: window.getComputedStyle(current).zIndex
                });
                current = current.parentElement;
            }
            result.hierarchy = hierarchy;
            
            // Element from point
            const rect = target.getBoundingClientRect();
            result.rect = rect;
            const centerX = rect.x + rect.width / 2;
            const centerY = rect.y + rect.height / 2;
            const elFromPoint = document.elementFromPoint(centerX, centerY);
            
            result.elementFromPoint = elFromPoint ? {
                tag: elFromPoint.tagName,
                className: elFromPoint.className,
                id: elFromPoint.id
            } : null;
            
            return result;
        }''')
        
        print(json.dumps(diag, indent=2))
        
        # Let's try 5 interaction methods to see which one works.
        # We will try them one by one, checking if the modal opens.
        
        modal_locator = page.locator('input[placeholder*="Search for"]')
        print("Waiting for overlay to disappear...")
        for _ in range(30):
            try:
                intercepted = await search_btn.evaluate('''el => {
                    const rect = el.getBoundingClientRect();
                    const topEl = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
                    if (!topEl) return false;
                    return !(el === topEl || el.contains(topEl));
                }''')
                if not intercepted:
                    print("Overlay disappeared!")
                    break
            except Exception:
                pass
            await asyncio.sleep(0.5)
            
        print("Wait complete. Trying methods...")
        methods = [
            {"name": "A. locator.click() on span", "action": lambda: search_btn.click(timeout=2000)},
            {"name": "A2. locator.click() on div wrapper", "action": lambda: page.locator('div[aria-label*="Search for Movies"]').first.click(timeout=2000)},
            {"name": "B. mouse.click(x,y)", "action": lambda: click_mouse(page, diag['rect'])},
            {"name": "C. HTMLElement.click()", "action": lambda: page.evaluate("document.querySelector('div[aria-label*=\"Search for Movies\"]').click()")},
            {"name": "D. dispatchEvent(MouseEvent)", "action": lambda: page.evaluate('''() => {
                const el = document.querySelector('div[aria-label*="Search for Movies"]');
                el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
            }''')},
            {"name": "E. dispatchEvent(pointerdown+mousedown+mouseup+click)", "action": lambda: page.evaluate('''() => {
                const el = document.querySelector('div[aria-label*="Search for Movies"]');
                el.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
                el.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                el.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                el.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}));
                el.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            }''')}
        ]
        
        async def click_mouse(pg, rect):
            await pg.mouse.click(rect['x'] + rect['width']/2, rect['y'] + rect['height']/2)

        print("Checking bottomSheet-model-close styles...")
        styles = await page.evaluate('''() => {
            const el = document.getElementById('bottomSheet-model-close');
            if (!el) return "Element not found";
            const rect = el.getBoundingClientRect();
            const comp = window.getComputedStyle(el);
            return JSON.stringify({
                display: comp.display,
                visibility: comp.visibility,
                pointerEvents: comp.pointerEvents,
                width: rect.width,
                height: rect.height,
                x: rect.x,
                y: rect.y,
                zIndex: comp.zIndex,
                opacity: comp.opacity
            }, null, 2);
        }''')
        print(styles)
        
        methods = [
            {"name": "mouse.click(x,y)", "action": lambda: click_mouse(page, diag['rect'])}
        ]
        
        for method in methods:
            print(f"\\nTrying method: {method['name']}")
            try:
                await method["action"]()
                await asyncio.sleep(2)
                if await modal_locator.is_visible(timeout=2000):
                    print(f"SUCCESS: {method['name']} opened the modal!")
                    break
                else:
                    print(f"FAILED: Modal did not appear.")
            except Exception as e:
                print(f"ERROR with {method['name']}: {e}")
                
        await browser.close()

if __name__ == "__main__":
    asyncio.run(run_investigation())
