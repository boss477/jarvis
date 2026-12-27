from ultron.mcp_server.browser import browser_open, browser_inspect_a11y, browser_batch_exec, browser_close

def test_browser_codemode():
    print("1. Opening browser to example.com...")
    res = browser_open("https://example.com")
    print("Open result:", res)

    print("\n2. Inspecting page with browser_inspect_a11y (ARIA snapshot)...")
    a11y = browser_inspect_a11y()
    print("Accessibility snapshot:\n", a11y)

    print("\n3. Testing browser_batch_exec in single turn...")
    batch_code = """
header = page.locator('h1').inner_text()
link_text = page.locator('a').inner_text()
return {'heading': header, 'link': link_text}
"""
    exec_res = browser_batch_exec(batch_code)
    print("Batch exec result:", exec_res)

    print("\n4. Closing browser...")
    close_res = browser_close()
    print("Close result:", close_res)

if __name__ == "__main__":
    test_browser_codemode()