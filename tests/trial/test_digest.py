import unittest

from digest import render


NOW = 20_000


def item(**changes):
    result = dict(id="private_123", state="building", heartbeat=NOW,
                  brief={"summary": {"idea": "Faster page loading", "change": "Pages now open sooner."}},
                  asks=[], answers=[], **{"class": "taste"})
    result.update(changes)
    return result


def ask(**changes):
    result = dict(letter="secret", problem="Choose the page color", options=["Blue", "Green"],
                  recommend=1, reason="it is easier to read", default_by="2026-11-15")
    result.update(changes)
    return result


class DigestTests(unittest.TestCase):
    def test_same_render_is_silent(self):
        first = render([item()], now=NOW)
        self.assertEqual(render([item()], first, NOW), "")

    def test_staleness_emits_once(self):
        items = [item()]
        fresh = render(items, now=NOW)
        stale = render(items, previous=fresh, now=NOW + 7201)
        self.assertTrue(stale)
        self.assertEqual(render(items, previous=stale, now=NOW + 9000), "")

    def test_stale_boundary_and_done_priority(self):
        self.assertIn("## In progress\n- 1", render([item(heartbeat=NOW - 7200)], now=NOW))
        stale = render([item(heartbeat=NOW - 7201)], now=NOW)
        self.assertIn("## Status unknown\n- Faster page loading", stale)
        done = render([item(state="done-checked", heartbeat=0)], now=NOW)
        self.assertIn("## Done (checked)\n- Faster page loading", done)
        self.assertIn("## Status unknown\n- None", done)

    def test_only_three_decisions(self):
        rendered = render([item(asks=[ask(letter=chr(65 + i)) for i in range(13)])], now=NOW)
        self.assertEqual(rendered.count("Recommend"), 3)
        self.assertIn("A: Choose", rendered)
        self.assertIn("C: Choose", rendered)
        self.assertIn("+10 more waiting", rendered)
        self.assertNotIn("secret", rendered)

    def test_one_way_has_no_default(self):
        rendered = render([item(asks=[ask()], **{"class": "one-way"})], now=NOW)
        self.assertNotIn("Default", rendered)
        self.assertIn("Recommend 1 because", rendered)

    def test_valid_default(self):
        rendered = render([item(asks=[ask()])], now=NOW)
        self.assertIn("Default if no answer by 2026-11-15: 1.", rendered)

    def test_unsafe_text_is_hidden(self):
        for unsafe in ["/root/foo", "./stuff", "https://example.com", "deadbeef1234",
                       "function_names", '{"message": "hello"}', "DEBUG failure",
                       "private_123", "123e4567-e89b-12d3-a456-426614174000"]:
            with self.subTest(unsafe=unsafe):
                rendered = render([item(state="done-checked", brief={"summary": {"idea": unsafe, "change": unsafe}}),
                                   item(asks=[ask(problem=unsafe, options=[unsafe, "Pause"], reason=unsafe,
                                                       default_by=unsafe)])], now=NOW)
                self.assertNotIn(unsafe, rendered)
                self.assertIn("Work completed", rendered)

    def test_raw_ask_and_answer_never_show(self):
        rendered = render([item(ask={"text": "RAW SECRET"}, answers=[{"text": "RAW ANSWER"}])], now=NOW)
        self.assertNotIn("RAW", rendered)

    def test_only_explicit_duy_answers_consume_asks(self):
        decision = ask(letter="A")
        for answer in [{"text": "A2", "author": "agent"},
                       {"text": "Duy said A2", "author": "duy"},
                       {"text": "A3", "author": "duy"}]:
            self.assertIn("Recommend", render([item(asks=[decision], answers=[answer])], now=NOW))
        self.assertNotIn("Recommend", render([item(asks=[decision], answers=[{"text": "A2", "author": "duy"}])], now=NOW))

    def test_awaiting_without_details_still_asks(self):
        self.assertIn("A: Choose how to continue", render([item(state="awaiting-duy")], now=NOW))

    def test_letters_stay_stable_after_answer(self):
        decisions = [ask(letter="A"), ask(letter="B")]
        rendered = render([item(asks=decisions, answers=[{"text": "A2", "author": "duy"}])], now=NOW)
        self.assertIn("B: Choose", rendered)
        self.assertNotIn("A: Choose", rendered)

    def test_missing_heartbeat_uses_intake_time(self):
        fresh = item(state="intake", heartbeat=None, ask={"at": NOW - 1})
        self.assertIn("## In progress\n- 1", render([fresh], now=NOW))
        fresh["ask"]["at"] = NOW - 7201
        self.assertIn("## Status unknown\n- Faster", render([fresh], now=NOW))
        self.assertIn("## In progress\n- 1", render([item(heartbeat=None)], now=NOW))

    def test_many_items_fit_one_screen(self):
        long_ask = ask(problem="Choose " + "a readable phrase " * 30,
                       options=["A readable choice " * 30] * 3, reason="Readable reason " * 30)
        items = [item(asks=[long_ask] * 12)]
        items += [item(state=state, heartbeat=0, brief={"summary": {"idea": "A useful change for readers", "change": "A long readable description " * 12}}) for state in ["done-checked", "blocked", "building"] for _ in range(50)]
        rendered = render(items, now=NOW)
        self.assertLessEqual(len(rendered.splitlines()), 40)
        self.assertTrue(all(len(line) <= 140 for line in rendered.splitlines()))


if __name__ == "__main__":
    unittest.main()
