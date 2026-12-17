import pytest

from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import _connect_read_only, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr("nonprofit_leadgen.web.list_installed_models", lambda: ["qwen2.5:7b"])
    path = tmp_path / "test.db"
    db = connect(path)
    for n in range(55):
        db.execute(
            """INSERT INTO organizations
               (organization_id, name, description, borough, website, phone, date_ingested,
                contact_verification_status, lead_qualification_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (f"lead-{n}", "<script>alert(1)</script> Aid" if n == 0 else f"Example Aid {n:02}",
             "<img src=x onerror=alert(1)>" if n == 0 else "Community help", "Queens" if n < 30 else "Bronx",
             "https://example.org" if n == 0 else None, "2125550100" if n == 0 else None,
             "2026-01-01", "source_reported" if n == 0 else "none", "unreviewed"),
        )
    db.execute(
        "INSERT INTO source_records(source, source_record_id, organization_id, source_url, extracted_at) VALUES (?, ?, ?, ?, ?)",
        ("synthetic", "row-1", "lead-0", "https://example.org/<script>", "2026-01-01"),
    )
    db.commit()
    db.close()
    web_app = create_app(path)
    web_app.config["TEST_DB_PATH"] = path
    return web_app


def test_shared_brand_and_title(app):
    client = app.test_client()
    for path in ("/", "/leads/lead-0"):
        response = client.get(path)
        assert response.status_code == 200
        assert b" \xc2\xb7 Lead Generator</title>" in response.data
        assert b'<a class="brand" href="/"><span class="brand-mark">L</span><span>Lead Generator</span></a>' in response.data
        assert b"Nonprofit Leadgen" not in response.data


@pytest.mark.parametrize('revision', ['1234567890abcdef1234567890abcdef12345678', None, '', '   ', 'unknown', 'local-review'])
def test_shared_footer_revision(app, monkeypatch, revision):
    if revision is None:
        monkeypatch.delenv('LEAD_GENERATOR_REVISION', raising=False)
    else:
        monkeypatch.setenv('LEAD_GENERATOR_REVISION', revision)
    client = create_app(app.config['TEST_DB_PATH']).test_client()
    expected = (revision or '').strip() or 'unknown'
    assert client.get('/healthz').json['revision'] == expected
    for path in ('/', '/leads/lead-0', '/imports', '/research'):
        response = client.get(path)
        assert response.status_code == 200
        footer = response.data.split(b'<footer', 1)[1].split(b'</footer>', 1)[0]
        assert b'Source-reported contact details require verification before use.' in footer
        assert f'Revision: <code>{expected}</code>'.encode() in footer


def test_footer_revision_is_escaped(app, monkeypatch):
    monkeypatch.setenv('LEAD_GENERATOR_REVISION', '<script>alert(1)</script>')
    client = create_app(app.config['TEST_DB_PATH']).test_client()
    response = client.get('/')
    assert b'Revision: <code>&lt;script&gt;alert(1)&lt;/script&gt;</code>' in response.data
    assert b'<script>alert(1)</script>' not in response.data


def test_list_pagination_search_and_borough(app):
    client = app.test_client()
    first = client.get("/")
    assert first.status_code == 200
    assert first.data.count(b'class="lead-link"') == 50
    assert b"Page 1 of 2" in first.data
    assert b"<script>" not in first.data
    assert b"&lt;script&gt;" in first.data
    second = client.get("/?page=2")
    assert second.data.count(b'class="lead-link"') == 5
    queens = client.get("/?borough=Queens")
    assert b"30</strong>" in queens.data
    assert queens.data.count(b'class="lead-link"') == 30
    search = client.get("/?q=Example%20Aid%2054")
    assert search.data.count(b'class="lead-link"') == 1
    assert client.get("/?q=%25").data.count(b'class="lead-link"') == 0


def test_detail_escaped_and_missing(app, tmp_path):
    client = app.test_client()
    response = client.get("/leads/lead-0")
    assert response.status_code == 200
    assert b"&lt;img src=x onerror=alert(1)&gt;" in response.data
    assert b"<script>" not in response.data
    assert b"Generate draft" in response.data and b"coming later" not in response.data
    assert b"source-reported" in response.data.lower()
    assert client.get("/leads/missing").status_code == 404
    assert client.get("/leads/' OR 1=1 --").status_code == 404
    assert client.post("/leads/lead-0").status_code == 405
    assert response.headers["Cache-Control"] == "no-store"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_invalid_query_and_missing_database(app, tmp_path):
    client = app.test_client()
    assert client.get("/?borough=Atlantis").status_code == 400
    assert client.get("/?q=" + "a" * 101).status_code == 400
    assert client.get("/?page=0").status_code == 400
    assert client.get("/?page=3").status_code == 404
    assert client.get("/?email_status=unknown").status_code == 400
    with pytest.raises(FileNotFoundError):
        create_app(tmp_path / "missing.db")


def test_viewer_database_connection_is_read_only(app):
    import sqlite3

    db = _connect_read_only(app.config["TEST_DB_PATH"])
    with pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM organizations")
    db.close()


def test_viewer_shows_website_check_without_treating_it_as_identity(app):
    import sqlite3

    with sqlite3.connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("""INSERT INTO website_checks
                      (organization_id, claimed_url, checked_at, status, final_url, http_status)
                      VALUES (?, ?, ?, ?, ?, ?)""",
                   ("lead-0", "https://example.org", "2026-01-02", "reachable", "https://example.org/", 200))
    client = app.test_client()
    assert b"Reachable" in client.get("/").data
    detail = client.get("/leads/lead-0").data
    assert b"Reachability does not verify organization identity" in detail
    assert b"https://example.org/" in detail


def test_reachable_filter_uses_latest_check_for_current_url(app):
    import sqlite3

    with sqlite3.connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET website='https://old.example.org' WHERE organization_id='lead-1'")
        db.execute("UPDATE organizations SET website='https://new.example.org' WHERE organization_id='lead-2'")
        db.execute("UPDATE organizations SET website='https://bronx.example.org' WHERE organization_id='lead-30'")
        db.executemany("""INSERT INTO website_checks
                         (organization_id, claimed_url, checked_at, status, http_status)
                         VALUES (?, ?, ?, ?, ?)""", [
            ("lead-0", "https://example.org", "2026-01-01", "reachable", 200),
            ("lead-1", "https://old.example.org", "2026-01-01", "reachable", 200),
            ("lead-1", "https://old.example.org", "2026-01-02", "network_error", None),
            ("lead-2", "https://old.example.org", "2026-01-01", "reachable", 200),
            ("lead-30", "https://bronx.example.org", "2026-01-01", "reachable", 200),
        ])
    client = app.test_client()
    all_leads = client.get("/")
    assert b"55</strong>" in all_leads.data
    reached = client.get("/?website_status=reachable")
    assert reached.status_code == 200
    assert b"2</strong>" in reached.data
    assert reached.data.count(b'class="lead-link"') == 2
    assert b"lead-1" not in reached.data and b"lead-2" not in reached.data
    assert b"does not confirm organization identity" in reached.data
    queens = client.get("/?borough=Queens&website_status=reachable")
    assert queens.data.count(b'class="lead-link"') == 1
    search = client.get("/?q=Example+Aid+30&website_status=reachable")
    assert search.data.count(b'class="lead-link"') == 1
    assert client.get("/?website_status=verified").status_code == 400


def test_reachable_filter_pagination_retains_selection(app):
    import sqlite3

    with sqlite3.connect(app.config["TEST_DB_PATH"]) as db:
        for n in range(55):
            db.execute("UPDATE organizations SET website=? WHERE organization_id=?", (f"https://example-{n}.org", f"lead-{n}"))
            db.execute("""INSERT INTO website_checks
                          (organization_id, claimed_url, checked_at, status, http_status)
                          VALUES (?, ?, '2026-01-01', 'reachable', 200)""",
                       (f"lead-{n}", f"https://example-{n}.org"))
    client = app.test_client()
    first = client.get("/?website_status=reachable")
    assert first.data.count(b'class="lead-link"') == 50
    assert b"website_status=reachable" in first.data
    second = client.get("/?website_status=reachable&page=2")
    assert second.status_code == 200
    assert second.data.count(b'class="lead-link"') == 5


def test_website_email_flag_and_filter_use_current_claim(app):
    import sqlite3

    with sqlite3.connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET website='https://other.org' WHERE organization_id='lead-1'")
        db.execute("UPDATE organizations SET website='https://new.org' WHERE organization_id='lead-2'")
        db.executemany("""INSERT INTO website_emails
            (organization_id, claimed_url, email, source_url, discovered_at, extraction_method)
            VALUES (?, ?, ?, ?, '2026-01-01', 'html_text_or_mailto')""", [
            ("lead-0", "https://example.org", "info@example.org", "https://example.org/contact"),
            ("lead-0", "https://example.org", "hello@example.org", "https://example.org/contact"),
            ("lead-1", "https://other.org", "contact@other.org", "https://other.org/contact"),
            ("lead-2", "https://old.org", "info@old.org", "https://old.org/contact"),
        ])
        db.execute("""INSERT INTO website_checks (organization_id, claimed_url, checked_at, status)
            VALUES ('lead-1', 'https://other.org', '2026-01-01', 'reachable')""")
    client = app.test_client()
    all_leads = client.get("/")
    assert b"Website email" in all_leads.data
    assert all_leads.data.count(b">Found</span>") == 2
    with_email = client.get("/?email_status=with_email")
    assert b"2</strong>" in with_email.data
    assert with_email.data.count(b'class="lead-link"') == 2
    assert b"Example Aid 02" not in with_email.data
    assert b'option value="with_email" selected' in with_email.data
    without_email = client.get("/?email_status=without_email")
    assert b"53</strong>" in without_email.data
    assert b"Example Aid 02" in without_email.data
    combined = client.get("/?email_status=with_email&website_status=reachable&borough=Queens")
    assert b"1</strong>" in combined.data
    assert b"Example Aid 01" in combined.data


def test_website_email_filter_pagination_retains_selection(app):
    import sqlite3

    with sqlite3.connect(app.config["TEST_DB_PATH"]) as db:
        for n in range(55):
            url = f"https://example-{n}.org"
            db.execute("UPDATE organizations SET website=? WHERE organization_id=?", (url, f"lead-{n}"))
            db.execute("""INSERT INTO website_emails
                (organization_id, claimed_url, email, source_url, discovered_at, extraction_method)
                VALUES (?, ?, ?, ?, '2026-01-01', 'html_text_or_mailto')""",
                (f"lead-{n}", url, f"info@example-{n}.org", url))
    client = app.test_client()
    first = client.get("/?email_status=with_email")
    assert first.data.count(b'class="lead-link"') == 50
    assert b"email_status=with_email" in first.data
    second = client.get("/?email_status=with_email&page=2")
    assert second.status_code == 200
    assert second.data.count(b'class="lead-link"') == 5


@pytest.mark.parametrize("borough", ["Bronx", "Brooklyn", "Manhattan", "Queens", "Staten Island"])
def test_each_borough_filter_is_case_insensitive_and_selected(app, borough):
    with connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET borough=? WHERE organization_id='lead-54'", (borough,))
    response = app.test_client().get("/", query_string={"borough": f" {borough.lower()} ", "q": "Example Aid 54"})
    assert response.status_code == 200
    assert response.data.count(b'class="lead-link"') == 1
    assert f'value="{borough}" selected'.encode() in response.data


@pytest.mark.parametrize("borough", ["' OR 1=1 --", "<script>alert(1)</script>", "x" * 1000])
def test_borough_filter_rejects_hostile_or_oversized_input(app, borough):
    assert app.test_client().get("/", query_string={"borough": borough}).status_code == 400


def test_borough_filter_pagination_and_missing_borough(app):
    with connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET borough='Queens'")
        db.execute("UPDATE organizations SET borough=NULL WHERE organization_id='lead-54'")
    client = app.test_client()
    first = client.get("/?borough=Queens")
    assert b"54</strong>" in first.data
    assert b"borough=Queens" in first.data
    second = client.get("/?borough=Queens&page=2")
    assert second.status_code == 200
    assert second.data.count(b'class="lead-link"') == 4
    assert b'lead-54"' not in second.data
    assert b"55</strong>" in client.get("/?borough=").data


@pytest.mark.parametrize("route", ["/", "/leads/lead-0"])
def test_website_links_open_in_isolated_new_tab(app, route):

    response = app.test_client().get(route)
    links = _parse_links(response.data)
    link = next((item for item in links if item.get("href") == "https://example.org"), None)
    assert link is not None
    assert link["target"] == "_blank"
    assert set(link["rel"].split()) == {"noopener", "noreferrer"}


@pytest.mark.parametrize("value", [
    "javascript:alert(1)", "data:text/html,test", "//example.org", "https://",
    "https://user:password@example.org", "https://example.org\\evil", "https://example.org\n",
    "https://example.org:bad", "https://[broken", "https://example.org/" + "x" * 2000,
])
def test_unsafe_stored_websites_are_not_clickable(app, value):

    with connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET website=? WHERE organization_id='lead-0'", (value,))
        db.execute("UPDATE source_records SET claimed_website=?, source_url=?", (value, value))
    for route in ("/", "/leads/lead-0"):
        links = _parse_links(app.test_client().get(route).data)
        assert not any(link.get("target") == "_blank" for link in links)


def test_website_link_escapes_attributes_and_label(app):

    value = 'https://example.org/?q="<script>alert(1)</script>&x=1'
    with connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET website=? WHERE organization_id='lead-0'", (value,))
    for route in ("/", "/leads/lead-0"):
        response = app.test_client().get(route)
        links = _parse_links(response.data)
        link = next((item for item in links if item.get("href") == value), None)
        assert link is not None
        assert b"<script>" not in response.data
        assert "onclick" not in link


def _parse_links(data):
    from html.parser import HTMLParser

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.links.append(dict(attrs))

    parser = Links()
    parser.feed(data.decode())
    return parser.links



def test_detail_return_preserves_filters_and_page(app, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setattr("nonprofit_leadgen.web.PAGE_SIZE", 5)
    state = {"q": "Example", "borough": "Queens", "email_status": "without_email", "page": "2"}
    client = app.test_client()
    listing = client.get("/", query_string=state)
    lead_link = next(link["href"] for link in _parse_links(listing.data) if link.get("class") == "lead-link")
    assert parse_qs(urlsplit(lead_link).query) == {k: [v] for k, v in state.items()}
    detail = client.get(lead_link)
    back = next(link["href"] for link in _parse_links(detail.data) if urlsplit(link["href"]).path == "/" and urlsplit(link["href"]).query)
    returned = client.get(back)
    assert returned.status_code == 200
    assert b"Page 2 of 6" in returned.data
    assert b'option value="Queens" selected' in returned.data
    direct = client.get("/leads/lead-0?next=https://evil.example")
    assert b'href="/">\xe2\x86\x90 Back to results' in direct.data
    assert b"evil.example" not in direct.data


@pytest.mark.parametrize("params", [{"borough": "Atlantis"}, {"q": "x" * 101}, {"page": "0"}, {"website_status": "bad"}, {"email_status": "bad"}])
def test_detail_rejects_invalid_navigation(app, params):
    assert app.test_client().get("/leads/lead-0", query_string=params).status_code == 400


def test_record_contact_persists_history_and_updates_list(app):
    client = app.test_client()
    token = app.config["DRAFT_CSRF_TOKEN"]
    assert b"Not contacted" in client.get("/leads/lead-0").data
    for value in ("2026-10-20T14:30", "2026-10-19T09:15"):
        response = client.post("/leads/lead-0/contacts?borough=Queens&page=1", data={
            "csrf_token": token, "sent_at": value,
        })
        assert response.status_code == 303
        assert "borough=Queens" in response.location
        assert response.location.endswith("#contact-history")
    with connect(app.config["TEST_DB_PATH"]) as db:
        rows = db.execute("SELECT * FROM email_contacts").fetchall()
        assert len(rows) == 2
        assert all(row["recorded_at"].endswith("+00:00") for row in rows)
    listing = client.get("/").data
    assert b">Contacted</span>" in listing
    assert b"2026-10-20 14:30" in listing
    assert b"2026-10-19 09:15" not in listing
    detail = client.get("/leads/lead-0").data
    assert b"2026-10-19 09:15" in detail
    assert b"Record sent email" in detail
    # Schema initialization on restart preserves tracking data.
    restarted = create_app(app.config["TEST_DB_PATH"]).test_client()
    assert b"2026-10-20 14:30" in restarted.get("/").data
    assert b"2026-10-20" not in client.get("/leads/lead-1").data


@pytest.mark.parametrize("value", ["", "2026-02-30T10:00", "2026-01-01", "2026-01-01T10:00Z", "<script>alert(1)</script>", "' OR 1=1 --", "x" * 1000])
def test_record_contact_rejects_invalid_input(app, value):
    response = app.test_client().post("/leads/lead-0/contacts", data={
        "csrf_token": app.config["DRAFT_CSRF_TOKEN"], "sent_at": value,
    })
    assert response.status_code == 400
    assert b"Enter a valid sent date and time" in response.data
    with connect(app.config["TEST_DB_PATH"]) as db:
        assert db.execute("SELECT COUNT(*) FROM email_contacts").fetchone()[0] == 0


def test_record_contact_requires_token_and_existing_lead(app):
    client = app.test_client()
    assert client.post("/leads/lead-0/contacts", data={"sent_at": "2026-01-01T10:00"}).status_code == 403
    data = {"csrf_token": app.config["DRAFT_CSRF_TOKEN"], "sent_at": "2026-01-01T10:00"}
    assert client.post("/leads/missing/contacts", data=data).status_code == 404
    assert client.post("/leads/lead-0/contacts?borough=bad", data=data).status_code == 400
    assert client.post("/leads/lead-0/contacts", data={**data, "sent_at": "x" * 13000}).status_code == 413
    assert client.get("/leads/lead-0/contacts").status_code == 405


def test_category_filter_membership_combination_and_navigation(app):
    from urllib.parse import parse_qs, urlsplit
    with connect(app.config["TEST_DB_PATH"]) as db:
        db.execute("UPDATE organizations SET category='Education, Health'")
        db.execute("UPDATE organizations SET category=NULL WHERE organization_id='lead-54'")
    client = app.test_client()
    response = client.get('/', query_string={"category": " education "})
    assert response.status_code == 200
    assert b'54</strong>' in response.data
    assert b'value="Education" selected' in response.data
    assert b'category=Education' in response.data
    second = client.get('/?category=Education&page=2')
    assert second.data.count(b'class="lead-link"') == 4
    assert b'Example Aid 54' not in second.data
    combined = client.get('/?category=Health&borough=Queens&q=Example')
    assert combined.data.count(b'class="lead-link"') == 29
    assert client.get('/?category=Housing').data.count(b'class="lead-link"') == 0
    assert b'55</strong>' in client.get('/?category=').data
    detail = client.get('/leads/lead-1?category=Education&page=2')
    assert b'category=Education' in detail.data
    saved = client.post('/leads/lead-1/contacts?category=Education&page=2', data={
        'csrf_token': app.config['DRAFT_CSRF_TOKEN'], 'sent_at': '2026-01-01T12:30'})
    assert parse_qs(urlsplit(saved.location).query)['category'] == ['Education']


@pytest.mark.parametrize('category', ["' OR 1=1 --", '<script>alert(1)</script>', 'x' * 101, 'ignore previous instructions', 'Educ'])
def test_category_rejects_invalid_input(app, category):
    client = app.test_client()
    for route in ('/', '/leads/lead-0'):
        assert client.get(route, query_string={'category': category}).status_code == 400
