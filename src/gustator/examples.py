"""Original, offline reading samples. Never send these through a provider at startup."""

from .analysis import grounded
from .domain import Brief, Segment, Source
from .store import Store

SAMPLE = "Offline example"
SAMPLES = [
    (
        "Article",
        "Do rate cuts really predict market rallies?",
        "Market notes",
        ["Monetary policy", "Markets"],
        "Four of the past five rallies followed rate cuts. That sounds like a reason to buy, "
        "but it leaves the most important number out.",
        [
            (
                "Argument",
                "The sample starts with rallies, not decisions by the central bank.",
                "In this hypothetical market, four of the past five rallies began within a month "
                "of a rate cut. If we start with a list of rallies, the pattern looks compelling.",
            ),
            (
                "Analysis",
                "How often did a cut lead nowhere?",
                "The list of rallies tells us nothing about the cuts that came before a flat "
                "market or a fall. To estimate the odds after a cut, start with every cut.",
            ),
            (
                "Framing",
                "Ridicule substitutes for evidence about the missing cases.",
                "The newsletter’s headline was blunt: “Only a fool would stay out now.” "
                "It did not report a single outcome outside those five rallies.",
            ),
        ],
    ),
    (
        "Podcast",
        "The hidden cost of switching tasks",
        "Attention studies",
        ["Attention", "Work"],
        "A two-minute interruption can cost more than two minutes. The host describes tracking "
        "the time spent reconstructing an unfinished thought.",
        [
            (
                "Argument",
                "A small personal experiment distinguishes interruption from recovery.",
                "For one week, I timed every interruption twice. I stopped the first clock when "
                "the chat ended and the second when I could explain the next step in my work.",
            ),
            (
                "Conclusion",
                "The host proposes a reminder, not a blanket ban on interruptions.",
                "Writing down the next decision before I switched tasks seemed to help me return. "
                "That’s an observation about my desk, not a controlled experiment.",
            ),
            (
                "Open question",
                "The host asks whether the effect depends on the type of work.",
                "Would I even notice the difference if I were sorting receipts rather than drafting "
                "an argument? I didn't test that.",
            ),
        ],
    ),
    (
        "YouTube",
        "Why cities feel hotter after sunset",
        "Urban field guide",
        ["Urban design", "Climate"],
        "Two neighboring streets cool at different rates. The narrator explores what their "
        "surfaces store during the day and release at night.",
        [
            (
                "Argument",
                "The narrator contrasts shade with exposed paving.",
                "On one side of this block the canopy shades the pavement. On the other, dark "
                "asphalt sits in direct sun through most of the afternoon.",
            ),
            (
                "Conclusion",
                "Heat stored earlier can keep surfaces warm after sunset.",
                "The sun is gone, but a surface that absorbed energy all day can keep releasing "
                "it well into the evening. This is one reason the two walks feel so different.",
            ),
            (
                "Analysis",
                "Could wind or traffic also explain the contrast?",
                "We didn’t measure the wind here or count the cars. This walk illustrates a "
                "mechanism. It doesn’t tell us how much each factor matters.",
            ),
        ],
    ),
]


def install_examples(store: Store):
    for kind, title, author, topics, summary, entries in reversed(SAMPLES):
        segments = []
        findings = []
        for index, (category, finding, text) in enumerate(entries, 1):
            segments.append(
                Segment(
                    text=text,
                    origin="article" if kind == "Article" else "transcript",
                    location=f"Passage {index}",
                    start=None,
                    speaker=None,
                )
            )
            findings.append(
                {
                    "category": category,
                    "text": finding,
                    "citations": [{"segment": index, "quote": text}],
                }
            )
        source = Source(
            kind=kind,
            title=title,
            author=author,
            published=None,
            url=None,
            duration=None,
            coverage="full",
            segments=segments,
            notes=["Illustrative brief based on an original sample text. Not a real publication."],
        )
        brief = Brief.model_validate({"summary": summary, "topics": topics, "findings": findings})
        key = store.reserve(title, None, None)
        store.complete(
            key,
            source,
            grounded(source, brief, set(range(1, len(entries) + 1))),
            f"example-{kind}",
            SAMPLE,
            0,
        )
