"""Runtime configuration for Sia.

Every tunable value lives here as a frozen dataclass with a default. Defaults
can be overridden from the environment (see :meth:`SiaConfig.from_env`), and
tests can build a config directly.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

from sia.prompts import Prompts


class ConfigError(ValueError):
    """Raised when a configuration value from the environment is invalid."""


@dataclass(frozen=True)
class OllamaSettings:
    """Settings applied only to Ollama models.

    Attributes:
        num_ctx: Context window in tokens. Ollama's default of 4096 silently
            truncates the start of the prompt once the tools and a long prompt are on.
        keep_alive: How long Ollama keeps the model loaded while idle. A model
            that has been unloaded costs several seconds to load again.
        reasoning: Whether thinking-capable models (e.g. Qwen3) think before
            answering. Off by default because it adds seconds to every reply.
        reserved_tokens: Part of ``num_ctx`` kept free for the system prompt,
            tool schemas and the model's reply. The rest is the budget for
            conversation history: once history nears it, old turns are summarized
            older turns instead of letting Ollama silently truncate the prompt.
    """

    num_ctx: int = 16384
    keep_alive: str = "30m"
    reasoning: bool = False
    reserved_tokens: int = 4096

    def __post_init__(self) -> None:
        """Check that some of the context window is left for history.

        Raises:
            ConfigError: If ``reserved_tokens`` leaves no room for history.
        """
        if self.reserved_tokens >= self.num_ctx:
            raise ConfigError(
                f"reserved_tokens ({self.reserved_tokens}) must be smaller than "
                f"num_ctx ({self.num_ctx})"
            )

    @property
    def history_tokens(self) -> int:
        """Tokens available for conversation history."""
        return self.num_ctx - self.reserved_tokens


@dataclass(frozen=True)
class LogSettings:
    """Where and how much Sia logs.

    Logs go to a rotating file, never to the chat. Message text is only logged
    at ``DEBUG``, so the default level keeps conversations out of the log.

    Attributes:
        level: Minimum level for Sia's own messages.
        file: Log file. ``None`` means the platform's standard log directory.
        max_bytes: Size at which the file is rotated.
        backup_count: Number of rotated files kept.
    """

    LEVELS: ClassVar[tuple[str, ...]] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

    level: str = "INFO"
    file: Path | None = None
    max_bytes: int = 1_000_000
    backup_count: int = 3


@dataclass(frozen=True)
class ServerSettings:
    """Settings for the local HTTP server that clients such as the overlay use.

    The server only ever listens on the loopback address; that is not
    configurable, because anything else would expose the agent to the network.

    Attributes:
        port: TCP port on ``127.0.0.1``.
        max_message_chars: Longest chat message the server accepts.
        max_name_chars: Longest name the assistant may be given.
        startup_timeout: Seconds ``sia start`` waits for the server to answer.
        stop_timeout: Seconds ``sia stop`` waits for the server to exit.
        wake_after_seconds: How long the server must have been idle before a client opening its
            chat box makes it get the model ready again. Ollama unloads an idle model, and loading
            it takes seconds the user would otherwise wait through after typing.
        heartbeat_seconds: How long a reply stream may stay silent before the server
            sends a keep-alive comment, so clients with a read timeout don't drop a
            healthy connection while the model is thinking.
        data_dir: Where the token and server files live. ``None`` means the
            platform's standard directory.
    """

    HOST: ClassVar[str] = "127.0.0.1"

    port: int = 8927
    max_message_chars: int = 20_000
    max_name_chars: int = 40
    startup_timeout: float = 30.0
    stop_timeout: float = 15.0
    heartbeat_seconds: float = 10.0
    wake_after_seconds: float = 120.0
    data_dir: Path | None = None

    def __post_init__(self) -> None:
        """Check that the port and heartbeat interval are valid.

        Raises:
            ConfigError: If ``port`` is outside 1-65535, or ``heartbeat_seconds``
                is not positive.
        """
        if not 0 < self.port < 65536:
            raise ConfigError(f"port must be between 1 and 65535, got {self.port}")
        if self.heartbeat_seconds <= 0:
            raise ConfigError(f"heartbeat_seconds must be positive, got {self.heartbeat_seconds}")
        if self.wake_after_seconds < 0:
            raise ConfigError(
                f"wake_after_seconds must not be negative, got {self.wake_after_seconds}"
            )


@dataclass(frozen=True)
class InstallerSettings:
    """Where ``sia setup`` gets things from and puts them.

    Attributes:
        ollama_url: Address of the local Ollama server.
        ollama_download_url: Official macOS download of the Ollama app.
        ollama_app: Where the Ollama app lives.
        ollama_cli: The ``ollama`` command the Ollama app links into place.
        ollama_data: Where Ollama keeps its models. ``None`` means ``~/.ollama``.
        release_url: Where release files are published. ``{version}`` and ``{asset}``
            are filled in; the app is fetched by Sia's own version so the two always
            speak the same protocol.
        latest_url: Where the newest release's files are published (``{asset}`` is filled in).
        release_hosts: The only hosts a release download may come from, after redirects. A
            release is authenticated by its signature anyway; this keeps a download off any other
            server, and off plain http.
        app_asset: Name of the zipped macOS app in a release.
        wheel_prefix: A release's Python package is the file starting with this (``sia-``).
        constraints_asset: The file in a release that pins every dependency to a tested version.
        app_name: Name of the app bundle.
        app_dir: Where to put the app. ``None`` means ``~/Applications``.
        launch_agents_dir: Where login jobs go. ``None`` means ``~/Library/LaunchAgents``.
        service_label: launchd label of the server's login job.
        login_label: launchd label of the job that opens the app at login.
        wait_seconds: How long to wait for Ollama or the server to come up.
        ollama_app_seconds: How long the Ollama app gets to start its server by itself before
            setup starts the server inside the app directly (the app may wait for a click).
        ollama_binary: The program inside the Ollama app that runs its server.
    """

    ollama_url: str = "http://127.0.0.1:11434"
    ollama_download_url: str = "https://ollama.com/download/Ollama-darwin.zip"
    ollama_app: Path = Path("/Applications/Ollama.app")
    ollama_cli: Path = Path("/usr/local/bin/ollama")
    ollama_data: Path | None = None
    release_url: str = "https://github.com/Suman7495/sia/releases/download/v{version}/{asset}"
    latest_url: str = "https://github.com/Suman7495/sia/releases/latest/download/{asset}"
    release_hosts: tuple[str, ...] = (
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    )
    app_asset: str = "Sia.app.zip"
    wheel_prefix: str = "sia-"
    constraints_asset: str = "requirements.lock"
    app_name: str = "Sia.app"
    app_dir: Path | None = None
    launch_agents_dir: Path | None = None
    service_label: str = "ai.telekinesis.sia.server"
    login_label: str = "ai.telekinesis.sia.app"
    wait_seconds: float = 90.0
    ollama_app_seconds: float = 20.0
    ollama_binary: str = "Contents/Resources/ollama"

    def __post_init__(self) -> None:
        """Check that the release address can name a version and a file.

        Raises:
            ConfigError: If ``release_url`` lacks ``{version}`` or ``{asset}``.
        """
        for placeholder in ("{version}", "{asset}"):
            if placeholder not in self.release_url:
                raise ConfigError(f"release_url must contain {placeholder}")


@dataclass(frozen=True)
class WebSettings:
    """Settings for searching the web and reading pages.

    This is the one feature that sends something off the machine: the search
    query goes to DuckDuckGo, and pages are fetched from their sites.
    The model and the conversation stay local.

    Attributes:
        enabled: Whether the agent gets the web tools at all.
        max_results: Search results returned per search.
        max_page_chars: Most text of one page given to the model (about four
            characters per token, so the context window is not filled by one page).
        max_download_bytes: Most bytes read from one page.
        max_redirects: Redirects followed for one page, each checked again.
        timeout_seconds: Network timeout for a page.
        search_timeout_seconds: How long one search may take. The search engine either answers in
            a second or two or not at all, so waiting longer only makes the answer slower.
        search_attempts: Times a search is tried when the search engine does not answer.
        user_agent: Sent when fetching pages.
        region: The search engine's region, which decides the language of the results.
        engines: The engines ``ddgs`` asks first, as a comma-separated list, before it falls back to
            all of them. Its own "auto" spends seconds on engines that hang on many networks
            (DuckDuckGo's page): measured here, Yahoo answered in about 1 s while Brave, Startpage
            and Mojeek refused programs. Bing and Google are disabled by ``ddgs`` itself.
        wikipedia_language: Which Wikipedia is asked (``en``, ``de``...).
        temperature_unit: ``celsius`` or ``fahrenheit``, for weather answers.
        cache_seconds: How long a search result or a page is remembered, so a follow-up question
            on the same subject does not fetch it again.
        max_html_chars: Most HTML read from one page, so a huge or hostile page cannot stall it.
        weather_words: Pattern for words that make a question about the weather.
        weather_place: Pattern that introduces a place in such a question ("in", "near").
        weather_noise: Words of a weather question that are not part of a place name.
    """

    weather_words: str = (
        "\\b(weather|forecast|temperature|raining|rain|snowing|snow|sunny|"
        "humidity|windy|umbrella)\\b"
    )
    weather_place: str = "\\b(?:in|for|at|near|around)\\s+([^?.!,;]+)"
    weather_noise: tuple[str, ...] = (
        "a",
        "afternoon",
        "an",
        "and",
        "any",
        "are",
        "be",
        "can",
        "check",
        "could",
        "current",
        "currently",
        "do",
        "does",
        "evening",
        "forecast",
        "get",
        "give",
        "going",
        "hey",
        "hi",
        "how",
        "hows",
        "humidity",
        "i",
        "is",
        "it",
        "its",
        "latest",
        "like",
        "me",
        "morning",
        "my",
        "need",
        "now",
        "of",
        "on",
        "or",
        "our",
        "outside",
        "please",
        "rain",
        "raining",
        "right",
        "should",
        "show",
        "snow",
        "snowing",
        "some",
        "sunny",
        "tell",
        "temperature",
        "the",
        "there",
        "this",
        "to",
        "today",
        "tomorrow",
        "tonight",
        "umbrella",
        "was",
        "weather",
        "week",
        "weekend",
        "what",
        "whats",
        "will",
        "windy",
        "with",
        "would",
        "yesterday",
        "you",
    )

    enabled: bool = True
    max_results: int = 8
    max_page_chars: int = 6000
    max_download_bytes: int = 2_000_000
    max_redirects: int = 3
    timeout_seconds: float = 6.0
    search_timeout_seconds: float = 4.0
    search_attempts: int = 2
    user_agent: str = "Mozilla/5.0 (compatible; Sia; +https://github.com/Suman7495/sia)"
    region: str = "us-en"
    engines: str = "yahoo,brave,startpage,mojeek"
    wikipedia_language: str = "en"
    temperature_unit: str = "celsius"
    cache_seconds: float = 900.0
    max_html_chars: int = 1_000_000

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        limits = (
            self.max_results,
            self.max_page_chars,
            self.max_download_bytes,
            self.timeout_seconds,
            self.max_html_chars,
        )
        if any(limit <= 0 for limit in limits) or self.max_redirects < 0 or self.cache_seconds < 0:
            raise ConfigError("web search limits must be positive")


@dataclass(frozen=True)
class SystemSettings:
    """Settings for the tools that act on the Mac (open things, control media).

    Attributes:
        enabled: Whether the agent gets these tools. They only exist on macOS.
        command_timeout: Seconds a launched program may run before it is stopped.
        max_name_chars: Longest application name accepted.
        open_program: Program that opens apps, addresses, files and folders.
        script_program: Program that runs AppleScript, used for media and volume.
        media_players: Music apps the media tool may control, in order of preference.
        blocked_suffixes: Kinds of item never opened, because opening them runs a program.
    """

    enabled: bool = True
    command_timeout: float = 10.0
    max_name_chars: int = 100
    open_program: str = "open"
    script_program: str = "osascript"
    media_players: tuple[str, ...] = ("Music", "Spotify")
    blocked_suffixes: tuple[str, ...] = (
        ".app",
        ".command",
        ".sh",
        ".zsh",
        ".bash",
        ".tool",
        ".terminal",
        ".scpt",
        ".scptd",
        ".workflow",
        ".action",
        ".pkg",
        ".mpkg",
        ".dmg",
        ".jar",
        ".webloc",
        ".inetloc",
    )

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        if self.command_timeout <= 0 or self.max_name_chars <= 0:
            raise ConfigError("system tool limits must be positive")


@dataclass(frozen=True)
class ResearchSettings:
    """Settings for the ``research`` tool, which reads pages instead of only search snippets.

    Attributes:
        max_query_chars: Longest search query kept.
        keyword_words: Most words in the second search, made of the question's key words.
        pages: How many pages to read.
        listed: How many results are listed in the evidence, the rest of them with their search
            snippets only.
        max_per_host: Most pages from one site, so one site cannot fill the answer.
        page_chars: Most text kept from one page: the passages that match the question.
        total_chars: Most text returned to the model in all; the context window is small.
        links: How many ready-made source links are listed at the end of the evidence.
        code_blocks: How many code blocks from the pages are given to the model, so that it
            copies working code instead of writing its own.
        code_chars: Longest code block kept.
        address_bonus: Added to a page's score when the user wrote its address.
        authority_bonus: Added to a page's rank when its site is official, a reference or
            documentation (see :class:`SourceAuthority`).
        official_suffixes: Address endings of governments, universities and international bodies.
        reference_hosts: Reference works, health bodies and publishers of papers.
        docs_prefixes: First parts of an address that mean documentation (``docs.python.org``).
        docs_hosts: Sites that host the documentation of many projects.
        authority_sites: Where an extra search looks for questions about health, law or money.
        authority_words: Words in a question that make it one of those.
        grace_seconds: How long the slower searches and pages may take once one has answered.
        skip_hosts: Sites that need a login or are mostly video, so never worth reading.
        question_starts: First words that make a message a question for the web ("what", "how").
        question_words: Words anywhere in a message that ask for facts, advice or comparisons.
        chat_patterns: Regular expressions for messages that need no web even if they look like
            questions: small talk, questions about the user, arithmetic, commands for the Mac.
        greeting: Pattern for opening words that are not part of a question ("hey", "ok so").
        contractions: Spellings without an apostrophe and the word they stand for ("whats").
        app_generic_words: Words of an app's name that do not tell it apart ("microsoft").
        app_read_candidates: When an app's search finds several pages and none is the one the user
            named, this many or fewer are all read so the model chooses with them in front of it;
            with more, none is, and the model is shown the list.
        own_content: Pattern for a request about the user's own notes and documents.
        title_after: Pattern for a title named in a request ("called Trip").
    """

    greeting: str = "^\\s*(?:(?:hi|hello|hey|yo|ok|okay|so|well|please|there)\\b[\\s,!.:-]*)+"
    contractions: Mapping[str, str] = field(
        default_factory=lambda: {
            "whats": "what",
            "whos": "who",
            "wheres": "where",
            "hows": "how",
            "whens": "when",
            "whys": "why",
        }
    )
    app_generic_words: tuple[str, ...] = ("app", "apps", "files", "microsoft", "work")
    app_read_candidates: int = 2
    own_content: str = (
        "\\b(?:my|our)\\b.{0,40}\\b(?:notes?|pages?|docs?|documents?|wiki|"
        "workspace|roadmap|projects?|meeting notes|data ?room|notion)\\b|"
        "\\b(?:data ?room|meeting notes)\\b"
    )
    title_after: str = (
        "\\b(?:called|named|titled)\\s+(?:[\"“'](?P<quoted>[^\"”']+)[\"”']|"
        "(?P<plain>[^\"”'.,;\\n]+?)(?:\\s+(?:page|doc|document|database|and|"
        "with|in|on)\\b|[.,;\\n]|$))"
    )

    max_query_chars: int = 100
    keyword_words: int = 8
    pages: int = 4
    listed: int = 6
    max_per_host: int = 2
    page_chars: int = 1500
    total_chars: int = 4400
    links: int = 4
    code_blocks: int = 2
    code_chars: int = 600
    address_bonus: int = 20
    authority_bonus: int = 5
    official_suffixes: tuple[str, ...] = (
        ".gov",
        ".gov.uk",
        ".edu",
        ".ac.uk",
        ".int",
        ".mil",
        "europa.eu",
    )
    reference_hosts: tuple[str, ...] = (
        "wikipedia.org",
        "britannica.com",
        "nih.gov",
        "nhs.uk",
        "mayoclinic.org",
        "cochrane.org",
        "arxiv.org",
        "doi.org",
        "nature.com",
        "sciencedirect.com",
        "springer.com",
        "who.int",
    )
    docs_prefixes: tuple[str, ...] = ("docs", "developer", "developers", "learn", "devdocs")
    docs_hosts: tuple[str, ...] = ("readthedocs.io", "developer.mozilla.org", "github.io")
    authority_sites: tuple[str, ...] = ("nih.gov", "nhs.uk", "mayoclinic.org", "wikipedia.org")
    authority_words: tuple[str, ...] = (
        " safe ",
        " dose ",
        " dosage ",
        " symptom",
        " side effect",
        " interaction",
        " medicine",
        " medication",
        " pregnan",
        " disease",
        " treatment",
        " illness",
        " vitamin",
        " legal",
        " illegal",
        " law ",
        " tax ",
    )
    grace_seconds: float = 1.5
    question_starts: tuple[str, ...] = (
        "what",
        "who",
        "when",
        "where",
        "why",
        "how",
        "which",
        "is",
        "are",
        "was",
        "were",
        "does",
        "do",
        "did",
        "should",
        "can",
        "will",
    )
    question_words: tuple[str, ...] = (
        "recommend",
        "best",
        "compare",
        "versus",
        " vs ",
        "price",
        "cost of",
        "buy",
        "review",
        "latest",
        "news",
        "difference between",
        "tell me about",
        "look up",
        "search for",
        "find me",
        "alternatives",
        "competitors",
        "weather",
        "forecast",
        "temperature",
        "exchange rate",
        "stock price",
        "score",
        "how much",
        "how many",
        "opening hours",
        "near me",
        "tonight",
        "tomorrow",
        "right now",
        "this week",
        "release date",
        "population",
    )
    chat_patterns: tuple[str, ...] = (
        r"\b(my|mine|i told you|remember that|forget that|you remember)\b",
        r"^(thanks|thank you|good (morning|evening|night))\b",
        r"\b(how are you|what'?s up|who are you|what is your name|what are you)\b",
        r"\byou (just )?(said|explained|explain|told|mentioned|wrote)\b",
        r"\d\s*(\+|-|\*|/|x|times|plus|minus|divided by)\s*\d",
        r"^(open|launch|play|pause|skip|mute|unmute|set the volume)\b",
        r"^(do|are) you\b",
        r"^(can|could|would|will) you (open|play|pause|skip|write|help|remember|forget)\b",
    )
    skip_hosts: tuple[str, ...] = (
        "youtube.com",
        "youtu.be",
        "facebook.com",
        "instagram.com",
        "tiktok.com",
        "x.com",
        "twitter.com",
        "pinterest.com",
        "linkedin.com",
        "reddit.com",
    )

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        limits = (
            self.max_query_chars,
            self.keyword_words,
            self.pages,
            self.listed,
            self.max_per_host,
            self.page_chars,
            self.total_chars,
            self.links,
            self.code_blocks,
            self.code_chars,
            self.grace_seconds,
        )
        if min(limits) <= 0:
            raise ConfigError("research limits must be positive")


@dataclass(frozen=True)
class MemorySettings:
    """Settings for what Sia remembers between conversations.

    Memory is kept in one file in the data directory, readable only by you. Turn it off and
    Sia forgets everything when it stops, as before.

    Attributes:
        enabled: Whether anything is kept on disk.
        max_fact_chars: Longest fact accepted. A fact is one short sentence.
        max_facts: Most facts kept; past that, one has to be forgotten first.
        inject_facts: How many facts, the most recently confirmed, are told to the model. They
            do not depend on what is being said: a prompt that changes from message to message
            makes Ollama redo its work on the whole prompt, which costs seconds. Older facts are
            found with the ``recall`` tool.
        inject_chars: Most text of facts put in the prompt, since the context window is small.
        recall_results: Most results of a search through memory.
        snippet_chars: Longest excerpt of a past message shown in search results.
        restore_chars: Most text of the last conversation put back when Sia starts.
        inject_activity: How many of the latest things Sia did for the user (a page changed, a
            message written) are told to the model, so "did that work?" and "expand it" know what
            "it" is, also after a restart. Only the last ``activity_window_seconds`` count.
        activity_window_seconds: How far back those go.
        max_activity: Most activity entries kept; the oldest go first.
        max_samples: Most writing samples kept for each kind of place (chat, email, social).
        min_sample_chars: Shortest text kept as a sample of how the user writes.
        max_sample_chars: Longest sample kept (the rest is cut).
        capture_max_chars: Longest message from which facts are picked up by themselves.
            Longer text is a paste, not the user speaking about themselves.
        roles: Pattern of job titles that "I am a ..." may state.
        relations: Pattern of people and pets that "my ... is ..." may name.
        not_names: Words that are not a name after "my name is".
        vague_objects: Words that make "I like ..." too vague to keep.
        preference_verbs: Verbs of "I like/hate ..." and how a fact states each.
        command_remember: Pattern for "remember that ..." (the fact is group 1).
        command_forget: Pattern for "forget ..." (what to forget is group 1).
        command_recall: Pattern for "what do you remember about me".
        command_where: Pattern for "where am I".
        command_this: Words that make "remember ..." mean the selection.
        command_secret: Pattern for what is never kept (passwords, keys, card numbers).
        command_verbs: First-person verbs and their third-person form, for stating a fact.
        company_fields: The details of the user's company that are kept, in this order: key and
            the label shown in the dashboard and told to the model.
        company_field_chars: Longest text of one company detail (the rest is cut).
        company_inject_chars: Most text of the company profile put in the prompt.
    """

    company_fields: tuple[tuple[str, str], ...] = (
        ("name", "Company name"),
        ("description", "What the company does"),
        ("website", "Website"),
        ("product_docs", "Product documentation"),
        ("youtube", "YouTube"),
        ("linkedin", "LinkedIn"),
        ("twitter", "X / Twitter"),
        ("registration", "Company registration number"),
        ("address", "Address"),
        ("customers", "Example customers"),
        ("audience", "Who it sells to"),
        ("notes", "Anything else Sia should know"),
    )
    company_field_chars: int = 1200
    company_inject_chars: int = 2400
    roles: str = (
        "engineer|developer|designer|founder|co-?founder|ceo|cto|coo|cfo|"
        "manager|director|student|teacher|professor|doctor|nurse|lawyer|"
        "researcher|writer|consultant|analyst|scientist|architect|marketer|"
        "accountant|freelancer|entrepreneur|investor|recruiter"
    )
    relations: str = (
        "wife|husband|partner|girlfriend|boyfriend|son|daughter|brother|sister|"
        "mother|father|mom|dad|boss|manager|cofounder|co-founder|colleague|dog|"
        "cat"
    )
    not_names: tuple[str, ...] = (
        "a",
        "an",
        "fine",
        "here",
        "just",
        "not",
        "ok",
        "so",
        "sorry",
        "the",
        "there",
        "very",
    )
    vague_objects: tuple[str, ...] = (
        "her",
        "him",
        "it",
        "so",
        "that",
        "them",
        "these",
        "this",
        "those",
        "to",
        "too",
        "you",
    )
    preference_verbs: Mapping[str, str] = field(
        default_factory=lambda: {
            "prefer": "prefers",
            "like": "likes",
            "love": "loves",
            "enjoy": "enjoys",
            "hate": "hates",
            "dislike": "dislikes",
            "don't like": "does not like",
            "do not like": "does not like",
        }
    )
    command_remember: str = (
        "^\\s*(?:please\\s+|hey\\s+|can you\\s+|could you\\s+)?(?:remember|"
        "memori[sz]e|make a note|note down|note|save|keep in mind|"
        "don'?t forget|do not forget)\\b(?:\\s+that)?\\s*[:,-]?\\s*(.*)$"
    )
    command_forget: str = "^\\s*(?:please\\s+)?forget\\b(?:\\s+(?:about|that))?\\s+(.+)$"
    command_recall: str = (
        "^\\s*(?:hey\\s+)?(?:what|which)\\b.*\\b(?:do you|have you|"
        "did you)\\b.*\\b(?:know|remember|learned|learnt|stored|"
        "saved)\\b.*\\b(?:about me|about us|so far)?\\s*\\??\\s*$|^\\s*(?:show|"
        "list)\\s+(?:me\\s+)?(?:my\\s+)?(?:memory|memories|"
        "what you remember)\\b"
    )
    command_where: str = (
        "^\\s*(?:hey\\s+)?(?:where am i|where are we|where do i live|what(?:'s|"
        " is) my (?:current )?(?:location|city|place))\\b"
    )
    command_this: tuple[str, ...] = ("all this", "it", "that", "this", "this one")
    command_secret: str = (
        "\\b(?:password|passcode|passphrase|secret|api[ -]?key|token|"
        "credit card|card number|cvv|iban|ssn|social security|private key)\\b"
    )
    command_verbs: Mapping[str, str] = field(
        default_factory=lambda: {
            "am": "is",
            "have": "has",
            "like": "likes",
            "love": "loves",
            "hate": "hates",
            "prefer": "prefers",
            "work": "works",
            "live": "lives",
            "need": "needs",
            "want": "wants",
            "use": "uses",
            "study": "studies",
            "own": "owns",
            "drive": "drives",
            "speak": "speaks",
            "play": "plays",
        }
    )

    enabled: bool = True
    inject_activity: int = 5
    activity_window_seconds: int = 86_400
    max_activity: int = 500
    max_samples: int = 30
    min_sample_chars: int = 30
    max_sample_chars: int = 600
    capture_max_chars: int = 400
    max_fact_chars: int = 300
    max_facts: int = 200
    inject_facts: int = 10
    inject_chars: int = 900
    recall_results: int = 5
    snippet_chars: int = 240
    restore_chars: int = 24_000

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        limits = (
            self.max_fact_chars,
            self.max_facts,
            self.inject_facts,
            self.inject_chars,
            self.recall_results,
            self.snippet_chars,
            self.restore_chars,
            self.inject_activity,
            self.activity_window_seconds,
            self.max_activity,
            self.max_samples,
            self.min_sample_chars,
            self.max_sample_chars,
            self.capture_max_chars,
        )
        if min(limits) <= 0:
            raise ConfigError("memory limits must be positive")


@dataclass(frozen=True)
class ScreenSettings:
    """Settings for what the user was looking at, which the Mac app may send with a message.

    Attributes:
        enabled: Whether the server accepts and uses it.
        max_selection_chars: Most selected text given to the model (the rest is cut).
        max_field_chars: Longest app name, window title or address given to the model.
        max_page_chars: Most text of the page or document behind the context given to the model.
        max_typing_chars: Most text given from the field the user is typing in (around the cursor).
        max_visible_chars: Most text given from what is visible in the window.
        web_words: Words in a message that ask for the web outright ("search", "news", "weather").
            Only these send a question to the web when something relevant could be on the screen.
        screen_words: Words in a message that mean it is about what is on screen or being typed
            ("reply to this email", "continue", "fix this"). Only then are the typed text and the
            window text given to the model: they cost seconds of reading and change every message.
        page_words: Words in a message that mean it is about the page or document the user has
            open ("summarize this page"). Only then is the page read, and only if nothing is
            selected: a selection is what the user means.
        document_suffixes: File types read from disk when the context is a local document. Types
            that hold secrets (keys, ``.env``) are not in the list, and nor are hidden files.
        max_file_bytes: Largest file read.
        app_page_words: Words in a message about the page the user has open in a connected app
            ("add a paragraph", "expand it"). Then that page is read through the app, first.
        noise_pattern: Lines of window or page text that are only a notice from the page or
            browser ("JavaScript must be enabled"), never what the user is working on. They are
            left out: the model once answered with one as if it were the page.
    """

    enabled: bool = True
    app_page_words: tuple[str, ...] = (
        "page", "paragraph", "para", "section", "heading", "text", "note", "doc", "add", "write",
        "expand", "edit", "rewrite", "shorten", "summar", "translate", "explain", "continue",
        "it", "this", "that", "here", "fix", "change", "update", "append",
    )  # fmt: skip
    noise_pattern: str = (
        r"(?i)javascript (?:must be|is|needs to be) (?:enabled|turned on)|enable javascript"
        r"|your browser (?:does not|doesn't) support|please (?:enable|turn on) cookies"
    )
    max_selection_chars: int = 6000
    max_field_chars: int = 300
    max_page_chars: int = 5000
    max_typing_chars: int = 1500
    max_visible_chars: int = 3000
    web_words: tuple[str, ...] = (
        "search",
        "google",
        "look up",
        "lookup",
        "online",
        "on the web",
        "internet",
        "news",
        "latest",
        "weather",
        "forecast",
        "stock price",
        "exchange rate",
        "score",
        "who won",
        "price of",
        "how much does",
    )
    screen_words: tuple[str, ...] = (
        "this email",
        "this message",
        "this thread",
        "this chat",
        "this conversation",
        "this code",
        "this error",
        "this screen",
        "this window",
        "this text",
        "this draft",
        "my screen",
        "the screen",
        "the window",
        "on screen",
        "reply",
        "respond",
        "continue",
        "finish",
        "fix this",
        "improve",
        "proofread",
        "draft",
        "summarize",
        "summarise",
        "summary",
        "tl;dr",
        "translate",
        "explain",
        "what does this",
        "what is this",
        "what's this",
        "what am i",
        # Leaning to the screen: a bare "this", "that" or "it" points at something in front of the
        # user. If the guess is wrong, the user is asked whether to search online.
        " this ",
        " that ",
        " it ",
        "email",
        "document",
        # Someone on screen, who is not named in the message.
        " she ",
        " he ",
        " her ",
        " his ",
        " they ",
        " their ",
        " them ",
        "the sender",
        "the author",
    )
    page_words: tuple[str, ...] = (
        "this page",
        "this article",
        "this site",
        "this website",
        "this link",
        "this document",
        "this file",
        "this pdf",
        "this paper",
        "this post",
        "the page",
        "the article",
        "the document",
        "summarize",
        "summarise",
        "summary",
        "tl;dr",
        "key points",
        "what is this",
        "what does this",
        "what's this",
        "translate",
        "explain this",
        "proofread",
    )
    document_suffixes: tuple[str, ...] = (
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".html",
        ".htm",
        ".log",
        ".py",
        ".js",
        ".ts",
        ".swift",
        ".pdf",
    )
    max_file_bytes: int = 5_000_000

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        limits = (
            self.max_selection_chars,
            self.max_field_chars,
            self.max_page_chars,
            self.max_typing_chars,
            self.max_visible_chars,
            self.max_file_bytes,
        )
        if min(limits) <= 0:
            raise ConfigError("screen limits must be positive")


@dataclass(frozen=True)
class ExecutionSettings:
    """How long an approval lasts and how far it reaches (what the user said yes to).

    Attributes:
        once_seconds: How long an approval of one exact action may wait to be used.
        scoped_seconds: How long "any such action" lasts once the user chose it.
        scoped_uses: Most times it may be used in that time.
        describe_chars: Most characters of an action's description shown in the question.
        task_seconds: How long what the user approved for a task (its drafts, its page) lasts.
        task_uses: Most changes one approval of a task allows (a batch of drafts).
    """

    once_seconds: float = 600.0
    scoped_seconds: float = 600.0
    scoped_uses: int = 20
    describe_chars: int = 400
    task_seconds: float = 7200.0
    task_uses: int = 200


@dataclass(frozen=True)
class DiscoverySettings:
    """How the model finds a tool that is not in its prompt (``find_tools``, ``use_tool``).

    Attributes:
        top: Most tools one search returns.
        result_chars: Most characters of one search's answer (a tool's name, what it does and the
            arguments it needs). A local model reads the answer at the prompt's speed.
        name_weight: How much more a word of the tool's name counts than one of its description.
        arguments_weight: The same for the names of its arguments.
        stem: Longer words are also indexed by their first letters, so "meetings" finds "meeting"
            in any language that inflects at the end. Zero turns it off.
        k1: How quickly repeating a word stops adding to the score (BM25).
        b: How much a long description is held against the tool (BM25).
    """

    top: int = 5
    result_chars: int = 1600
    name_weight: int = 3
    arguments_weight: int = 1
    stem: int = 5
    k1: float = 1.4
    b: float = 0.6


@dataclass(frozen=True)
class McpSettings:
    """Settings for connecting to apps through the Model Context Protocol (MCP).

    The apps to connect are listed in ``mcp.json`` in Sia's data folder. Every tool of a
    connected app costs prompt text on every message, so the number and size are limited.

    Attributes:
        enabled: Whether Sia connects to the apps in ``mcp.json`` at all.
        file_name: The file, inside the data folder, that lists the apps.
        startup_seconds: How long a server may take to start and list its tools.
        call_seconds: How long one tool call may take.
        max_result_chars: Most text of one result given to the model.
        max_prompt_chars: Most text, over all apps' tools (names, descriptions and argument
            lists), put straight into the prompt of every message. Microsoft 365's server has
            hundreds of tools with long argument lists, and a local model reads the prompt at
            about 250 tokens a second: unbounded, a plain "hi" took over a minute. What does not fit
            is left out, and Settings says so; the user ticks the tools they want.
        claim_pattern: A regular expression for a reply that says something was changed in an
            app ("I've added", "I created"). If one matches and no app tool ran, the reply
            carries a note saying nothing was changed: a small model otherwise reports success
            it never had.
        max_description_chars: Longest tool description kept.
        promise_pattern: A regular expression for a reply that only promises a step ("Let me
            fetch the page… one moment"). When the model ends its turn with such words and no
            tool call, it is told once to do the step now instead of announcing it.
        tool_hints: Short instructions that replace an app tool's own description (by the tool's
            name in the app). Some descriptions are thousands of characters and are cut to
            ``max_description_chars``, which loses the one rule that matters (Notion's update tool
            needs ``command`` set to ``insert_content`` to add text).
        callback_port: The port on 127.0.0.1 where the browser returns after signing in to a
            remote app. Fixed, because the app remembers it as part of Sia's registration.
        sign_in_seconds: How long the user has to finish signing in to a remote app.
        extra_paths: Folders added to the search path when an app is started. The server runs
            under launchd, whose path has only the system folders, so Homebrew's ``npx`` and
            ``node``, or ``uvx``, would not be found.
    """

    enabled: bool = True
    file_name: str = "mcp.json"
    startup_seconds: float = 60.0
    call_seconds: float = 30.0
    max_result_chars: int = 6000
    max_prompt_chars: int = 14000
    claim_pattern: str = (
        r"\bi(?:'ve| have)?\s+(?:now\s+|just\s+|successfully\s+|already\s+)?"
        r"(?:added|created|updated|written|wrote|sent|deleted|saved|posted|edited|appended|inserted|"
        r"taken care of|handled|confirmed|booked|scheduled|paid|completed|finished|replied|"
        r"forwarded|archived|moved|renamed|cancelled|canceled|set up|arranged|marked)\b"
        r"|\b(?:has|have|had) been (?:successfully |now )?(?:marked|added|updated|created|changed|"
        r"deleted|removed|sent|saved|moved|renamed|booked|scheduled)\b"
    )
    max_description_chars: int = 200
    promise_pattern: str = (
        r"\b(?:let me|i(?:'ll| will)|one moment|give me a moment|i need to|first,? i)\b"
        r".{0,60}\b(?:fetch|check|look|search|read|update|add|get|find|try|open|retrieve|insert)"
    )
    tool_hints: Mapping[str, str] = field(
        default_factory=lambda: {
            "notion-update-page": (
                "Change an EXISTING Notion page. To add text: command=insert_content, page_id=the "
                "page's address, content=the text in Markdown (added at the end). To change a "
                "line: "
                "command=update_content, content_updates=[{old_str: the exact old text, "
                "new_str: the new text}] (fetch the page first to copy the text exactly). To "
                "restructure: "
                "command=replace_content, new_str=the whole new text (to delete a line, leave "
                "it out). Never create a new page to edit one."
            ),
            "notion-create-pages": (
                "Create a NEW Notion page only when the user asks for a new page. Give "
                "pages=[{properties:{title:...}, content:Markdown}]. To change an existing page "
                "use notion-update-page."
            ),
            "notion-fetch": "Read a Notion page or database. id=the page's address or id.",
        }
    )
    callback_port: int = 8929
    sign_in_seconds: float = 300.0
    extra_paths: tuple[str, ...] = (
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "~/.local/bin",
        "~/.cargo/bin",
        "~/.volta/bin",
    )

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        limits = (
            self.startup_seconds,
            self.call_seconds,
            self.max_result_chars,
            self.max_prompt_chars,
            self.max_description_chars,
        )
        if min(limits) <= 0:
            raise ConfigError("MCP limits must be positive")


@dataclass(frozen=True)
class CLISettings:
    """Text shown by the command-line interface.

    Strings that are printed through ``rich`` may contain console markup.
    """

    prompt: str = "[bold cyan]You:[/bold cyan] "
    reply_label: str = "[bold cyan]Sia:[/bold cyan] "
    banner: str = "Sia is online. Type /help for commands or start chatting."
    goodbye: str = "Sia: Goodbye."
    spinner: str = "dots"
    thinking_status: str = "thinking..."
    loading_status: str = "loading model..."
    switching_status: str = "switching model..."
    interrupted: str = "[interrupted]"
    load_failed: str = "Could not load the model"
    new_conversation: str = "Started a new conversation."
    log_hint: str = "Details are in the log: {path}"
    memory_off: str = "Memory is turned off (SIA_MEMORY=false)."
    mcp_off: str = "Connections to other apps are turned off (SIA_MCP=false)."
    mcp_empty: str = (
        'No apps are connected. List them in {file} (see the README, "Connecting apps").'
    )
    mcp_header: str = "Connected apps:"
    memory_empty: str = "Sia has not remembered anything about you yet."
    memory_header: str = "What Sia remembers about you ({count} conversations stored):"
    memory_erased: str = "Forgot everything: all facts and all stored conversations."
    erase_usage: str = (
        "This forgets every fact and every stored conversation. To go ahead: /erase-memory yes"
    )


@dataclass(frozen=True)
class WriteSettings:
    """Settings for writing into the user's own text fields in other apps (LinkedIn, Slack...).

    Attributes:
        enabled: Whether the server answers write requests.
        places: For each kind of place, words that identify it: found in the app's name or
            identifier, the page's host, or the window title. The first kind that matches
            decides the style of what is written.
        reply_request: What an instruction looks like when it asks for a reply to the conversation
            ("write a reply", "respond to him"), not for a change of the text in the box: a draft
            already there is then only the user's idea for it.
        edit_verbs: Verbs that start one edit of a text ("remove", "shorten"); an instruction is
            split into steps only if every part starts with one.
        step_split: Pattern (regular expression) that separates the edits of one instruction.
        refers_back: Pattern for words that point at the last task ("again", "the same").
        sign_off: Pattern for an email's closing line followed by a name.
        gather_words: Pattern for words that mean a writing task needs facts from the web.
        topic_lead: Pattern for the lead of a writing request that comes before its topic.
        near_me: Pattern for "near me", "here": replaced by the place the user is in.
        translate_request: Pattern for "translate this into German": the language is the group
            ``language``, empty when none is named.
        translate_pair: The two languages a translation goes between when none is named: into the
            second if the text is in the first, else into the first.
        english_markers: Common English words; if enough of them are in a text it is English.
        english_marker_hits: How many of those make a text English.
        instruction_starts: Words a field's text may start with that make it an instruction
            ("reply that I agree") rather than a draft to polish.
        sample_count: How many of the user's own earlier texts for that place are shown to the
            model as examples of how they write.
        max_visible_chars: Most conversation text from the screen given to the model (its end
            is kept: the latest messages matter most).
        max_field_chars: Longest field text or selection given to the model.
        max_output_chars: Longest text written.
        edit_ordinals: Words for a place in a text ("second", "last") and their number (-1: last).
        edit_delete: Pattern for the verbs that delete ("remove", "get rid of").
        edit_polite: Pattern for polite words in front of an instruction, dropped before it is read.
        edit_units: Pattern for the parts of a text an instruction can name (paragraph, line...).
        edit_sign_off: Pattern for the start of a closing line ("best", "thanks").
        edit_greeting: Pattern for the start of an opening line ("hi", "dear").
    """

    edit_ordinals: Mapping[str, int] = field(
        default_factory=lambda: {
            "first": 1,
            "second": 2,
            "third": 3,
            "fourth": 4,
            "fifth": 5,
            "sixth": 6,
            "seventh": 7,
            "eighth": 8,
            "ninth": 9,
            "tenth": 10,
            "last": -1,
            "final": -1,
        }
    )
    edit_delete: str = "(?:delete|remove|drop|erase|cut|get rid of|take out)"
    edit_polite: str = "^(?:(?:please|can you|could you|would you|just|hey)\\s+)+"
    edit_units: str = "(?:paragraph|para|sentence|line)"
    edit_sign_off: str = (
        "^(?:best|regards|kind regards|best regards|warm regards|thanks|"
        "thank you|cheers|sincerely|yours|many thanks|with thanks|talk soon|"
        "take care)\\b"
    )
    edit_greeting: str = "^(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))\\b"

    enabled: bool = True
    places: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "chat": (
                "slack", "discord", "teams", "whatsapp", "telegram", "signal", "messenger",
                "mobilesms", "messages", "mattermost", "zulip", "google chat", "hangouts",
            ),
            "social": (
                "linkedin", "twitter", "x.com", "facebook", "instagram", "reddit", "threads",
                "mastodon", "bsky", "bluesky", "youtube", "medium", "substack",
            ),
            "email": (
                "mail.google", "outlook", "mail", "superhuman", "thunderbird", "spark", "proton",
            ),
            "code": (
                "xcode", "vscode", "visual studio", "cursor", "intellij", "pycharm", "github",
                "gitlab", "terminal", "iterm", "sublime", "zed",
            ),
        }
    )  # fmt: skip
    instruction_starts: tuple[str, ...] = (
        "write", "reply", "respond", "answer", "say", "tell", "ask", "draft", "compose", "make",
        "translate", "suggest", "give", "decline", "accept", "thank", "congratulate", "invite",
        "politely", "/g",
    )  # fmt: skip
    reply_request: str = (
        r"^\s*(?:please\s+)?(?:write|draft|compose)?\s*(?:a\s+|an\s+)?"
        r"(?:reply|response|answer)\b|^\s*(?:please\s+)?(?:reply|respond|answer)\b"
    )
    edit_verbs: tuple[str, ...] = (
        "delete", "remove", "add", "insert", "make", "change", "replace", "shorten", "lengthen",
        "rewrite", "rephrase", "translate", "fix", "correct", "capitalize", "capitalise",
        "move", "swap", "expand", "simplify", "soften", "tighten", "rename", "drop", "cut",
        "clean", "cleanup", "tidy", "format", "reformat", "condense", "reword", "polish",
    )  # fmt: skip
    step_split: str = (
        r"\s*(?:;|,\s*and then\b|\band then\b|,\s*then\b|\bthen\b|,\s*and\b|,|\band\b)\s*"
    )
    refers_back: str = (
        r"\b(?:again|same|redo|re-do|previous|before|last (?:one|email|message|reply|time)|"
        r"that (?:email|message|reply|one)|like (?:that|the last)|instead)\b"
    )
    sign_off: str = (
        r"(?P<head>(?:^|\n)(?:best|best regards|kind regards|warm regards|regards|sincerely|cheers|"
        r"thanks|thank you|yours|many thanks)[^\n]{0,15}[,.]?)[ \t]*\n+(?P<name>[A-Z][\w'-]*"
        r"(?: [A-Z][\w'-]*)?)\s*$"
    )
    gather_words: str = (
        r"\b(?:weather|forecast|temperature|look up|look for|find out|search|research|latest|news|"
        r"current|price of|how much|how many|score|stock|exchange rate|population|release date|"
        r"opening hours|facts about|statistics)\b"
    )
    topic_lead: str = (
        r"^(?:please\s+)?(?:write|draft|compose|reply|respond|send)\b.*?\b(?:about|saying|that|with|"
        r"including|mentioning|containing|on)\s+"
    )
    near_me: str = (
        r"\b(?:near me|nearby|around me|close to me|in my area|in my city|where i am|here)\b"
    )
    translate_request: str = (
        r"^(?:please\s+)?translate\b(?:\s+(?:this|it|that|the\s+(?:email|mail|text|message|draft)))?"
        r"(?:\s+(?:in)?to|\s+into|\s+in)?\s*(?P<language>[A-Za-z\u00c0-\u017f-]+(?:\s+[A-Za-z]+)?)?\s*[.!]?$"
    )
    translate_pair: tuple[str, str] = ("English", "German")
    english_markers: frozenset[str] = frozenset(
        {"the", "and", "you", "that", "with", "for", "have", "will", "please", "thanks", "would"}
    )
    english_marker_hits: int = 2
    sample_count: int = 3
    max_visible_chars: int = 4000
    max_field_chars: int = 4000
    max_output_chars: int = 3000

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        if min(self.sample_count, self.max_visible_chars, self.max_field_chars) <= 0:
            raise ConfigError("write limits must be positive")
        if self.max_output_chars <= 0:
            raise ConfigError("write limits must be positive")


Checklist = Mapping[str, Mapping[str, tuple[str, ...]]]
"""What a data room holds: each section, and in it each document with its telltale words."""


@dataclass(frozen=True)
class LinkedInSettings:
    """Sending connection requests slowly, from the user's own signed-in browser.

    LinkedIn's terms do not allow automation, and an account that sends too many, too fast, or
    too alike can be restricted. The defaults are deliberately slow; they are the user's to change.

    Attributes:
        daily_cap: Most requests sent in one calendar day (also counted across runs).
        interval_min_seconds: Shortest wait between two requests.
        interval_max_seconds: Longest wait; each wait is a random time between the two.
        start_hour: Requests are sent from this hour (local time) ...
        end_hour: ... until this hour; outside it the task ends and a later run continues.
        note_chars: Longest note (LinkedIn allows 300, and 200 on some accounts).
        only_strong: Send only to profiles whose headline shows the person at the company.
        send_without_note: When a note cannot be added (LinkedIn limits notes on free accounts),
            send the request without one; otherwise skip the person.
        with_note_pattern: Words in a request that ask for a note with each request ("with a
            note", "personalised"). Without them only the connection request is sent: no message.
        dry_run_pattern: Words in a request that mean "look, but do not click".
        settle_seconds: Seconds to let a LinkedIn page settle before it is read.
        connect_words: What the Connect button says, in the languages of the user's LinkedIn.
        pending_words: What a request already sent shows (button or label).
        more_words: The "More" menu, where Connect hides on some profiles.
        add_note_words: The button that adds a note to the request.
        send_words: The button that sends the request with the note.
        send_without_note_words: The button that sends it with no note.
        limit_pattern: Text LinkedIn shows when the weekly limit is reached.
        login_paths: Parts of an address that mean LinkedIn wants a sign-in.
    """

    daily_cap: int = 20
    interval_min_seconds: float = 180.0
    interval_max_seconds: float = 480.0
    start_hour: int = 8
    end_hour: int = 19
    note_chars: int = 200
    only_strong: bool = True
    send_without_note: bool = True
    with_note_pattern: str = (
        r"\b(?:with (?:a |an |the )?(?:personal |short |custom )?(?:note|message)|"
        r"add (?:a )?(?:note|message)|personali[sz]ed|mit (?:einer )?(?:nachricht|notiz))\b"
    )
    dry_run_pattern: str = r"\b(?:dry[- ]?run|test only|just check|do not send|don't send)\b"
    settle_seconds: float = 4.0
    connect_words: tuple[str, ...] = ("connect", "vernetzen", "se connecter", "conectar")
    pending_words: tuple[str, ...] = ("pending", "ausstehend", "en attente", "pendiente")
    more_words: tuple[str, ...] = ("more", "mehr", "plus", "más")
    add_note_words: tuple[str, ...] = ("add a note", "notiz hinzufügen", "ajouter une note")
    send_words: tuple[str, ...] = ("send", "senden", "envoyer", "enviar")
    send_without_note_words: tuple[str, ...] = (
        "send without a note", "ohne notiz senden", "envoyer sans note",
    )  # fmt: skip
    limit_pattern: str = (
        r"weekly invitation limit|invitation limit|Einladungslimit|limite d.invitations"
    )
    login_paths: tuple[str, ...] = ("/login", "/authwall", "/checkpoint", "/uas/")

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not sensible.
        """
        if self.daily_cap <= 0 or self.note_chars <= 0:
            raise ConfigError("the daily cap and the note length must be positive")
        if self.interval_min_seconds < 0 or self.interval_max_seconds < self.interval_min_seconds:
            raise ConfigError("the interval between requests must be 0 or more, and min <= max")
        if not 0 <= self.start_hour < self.end_hour <= 24:
            raise ConfigError("the sending hours must be a start before an end, within 0-24")


@dataclass(frozen=True)
class JobSettings:
    """Settings for tasks that run for minutes or hours in the background (see ``sia.jobs``).

    Attributes:
        enabled: Whether tasks can be started.
        output_dir: Where files a task makes are put; empty means ``~/Documents/Sia``.
        approval_seconds: How long a task waits for the user's answer to a question before it
            gives up (nothing is done without a yes).
        history: How many finished tasks are kept in the list.
        chunk_chars: Longest piece of a long text given to the model in one request.
        page_chars: Most text of one web page given to the model when listing companies.
        max_rows: Most rows a company list may have, whatever was asked.
        discovery_queries: Most searches made to find candidate companies.
        discovery_pages: Most pages read to find candidate companies.
        contacts_per_company: Most people looked for at one company.
        contact_roles: Most roles of one request searched at a company.
        contacts_listed: Most search results about people shown to the model at once.
        role_filler_words: Words of a job title that do not tell roles apart ("head", "of").
        leads_repeat_pattern: Words in a request that ask for the companies of an earlier list too
            (otherwise a list leaves out everything an earlier one delivered).
        leads_more_queries: Extra searches allowed when earlier lists left fewer new companies.
        team_enabled: Whether the people who work with a person found (the same team) are
            looked for.
        team_members_per_lead: Most colleagues taken for each person found.
        fit_min_chars: Least text (page and directory note) needed to judge whether a company fits.
        about_chars: How much of a company's home page is read to judge whether it fits.
        lead_score_weights: Points (about 100 in all) that make a lead's score: a person, a
            strong match, an address seen on the site or a likely guess, a phone, the profile,
            a company that fits, a website.
        email_patterns: How companies build addresses, most common first (``first.last``,
            ``f.last``, ``firstlast``...): tried in this order for a person.
        email_max_probes: Most addresses tried (asked of the company's mail server) per person.
        smtp_probe: Whether a company's mail server is asked if a mailbox exists (a conversation
            that stops before any mail is sent). Needs outgoing port 25, which many networks block.
        smtp_timeout: Seconds to wait for a mail server.
        smtp_pause_seconds: Pause between questions to mail servers, so as not to look like abuse.
        smtp_from: The sender address given to the mail server (empty: the null sender).
        smtp_helo: The name this computer gives the mail server (empty: its own host name).
        smtp_missing_pattern: Words in a server's refusal that say the mailbox does not exist.
        company_name_words: Most words in a company's name; longer is a slogan, not a name.
        discovery_skip_hosts: Sites never used to find companies (encyclopedias list the famous,
            not the useful).
        linkedin_batch: How many LinkedIn company results are read together by the model.
        linkedin: How connection requests are sent (cap, pace, hours, words of the buttons).
        save_every: How many companies are done between saves of the spreadsheet, so a stop or a
            crash keeps what was found.
        email_pages: Most pages of a company's own site read for e-mail addresses.
        email_paths: Where on a company's site addresses are usually shown.
        generic_emails: Names before the @ that belong to a team, not a person.
        directory_hosts: Sites that list companies but are not a company's own site.
        action_similarity: How alike two action items of a meeting must be (0 to 1) to count as
            the same one said twice.
        max_parallel_tasks: How many tasks run at once (one model serves them all); more wait.
        chat_first_seconds: How long a task waits before its next request to the model while the
            user's own reply (chat or writing) is being made: one Ollama serves both.
        interactive_kinds: Tasks the user is waiting for (they never wait for the chat).
        model_seconds: How long one request to the model may take before it counts as failed.
        model_tries: How often a failed request to the model is tried.
        model_backoff_seconds: How long to wait between two tries.
        max_failures_in_a_row: Items of one task that may fail one after the other before the
            task stops (something is wrong with the model or an app, not with the item).
        notes_title: Title of the data room page made in the notes app.
        profile_pages: How many pages are read about one company.
        market_sections: The parts of a market report; each is written in a request of its own,
            so the small model never writes the whole report at once.
        mail_sent_tool: Tool that lists a mail folder's messages (Microsoft Graph names). The
            connected app that offers a tool is the one used for it.
        mail_inbox_tool: Tool that lists the messages of the whole mailbox.
        mail_draft_tool: Tool that creates a draft (it never sends).
        mail_reply_all_tool: Tool that answers the sender and everyone else, as a draft.
        mail_reply_all_pattern: Words in the user's instruction that ask to answer everyone.
        mail_inbox_folder: The folder the open email is looked for in (not Sent, not Drafts).
        mail_reply_tool: Tool that creates a reply to a message as a draft: it keeps the thread,
            the recipients and the quoted email.
        mail_update_tool: Tool that changes a message (here: the text of the reply draft).
        mail_get_tool: Tool that reads one message, with its text.
        reply_recent_messages: How many of the newest messages are compared with the screen to find
            the email the user is looking at.
        reply_body_chars: Most characters of the email's text given to the model.
        reply_thread_chars: Most characters of the earlier thread given to the model as background.
        reply_style_samples: How many of the user's own emails are shown as examples of their tone.
        mail_quote_pattern: Where the quoted earlier mail starts in an email's text.
        reply_screen_chars: Most characters of the window's text used to find the email.
        notes_page_tool: Tool that creates a page in the notes app.
        notes_where_options: Most pages offered as the place to build the data room in.
        notes_where_queries: What is searched for pages to offer, when the request names none.
        notes_where_pattern: Finds the name of the page the request wants the data room built in
            (in quotes, or after "called", "named" or "titled").
        notes_where_tries: How many times a typed page name that is not found is asked again.
        notion_search_tool: Tool of the notes app that searches its pages.
        notion_pages: Most pages looked at when a data room is made from the notes app.
        mail_scan: Most messages read from a folder.
        followup_days: How far back "contacted" reaches when the request gives no period.
        followup_period_pattern: How a request names a period ("last 2 weeks", "yesterday"). The
            model's own number of days counts only when the request names one: it once made up 7.
        mail_unread_pattern: Words in a request that limit it to mail the user has not opened yet
            ("draft replies to my unread emails").
        followup_sent_words: Pattern for requests about mail the user sent that got no answer
            ("investors I wrote to who did not reply"); anything else about mail the user has
            not answered means mail they received.
        automated_subjects: Pattern for subjects of automatic mail (calendar answers such as
            "Accepted: ...", out-of-office replies, delivery failures): never replied to.
        automated_senders: Pattern for addresses of machines (no-reply, notifications, bulk
            mailers): never followed up and never replied to.
        bulk_preview: Pattern for the start of mass mail (unsubscribe links, "view in browser",
            discount offers, webinars): such a message is never judged or answered.
        max_followups: Most drafts one task makes.
        followup_batch: How many sent messages are judged in one request to the model.
        dataroom_suffixes: File types read for their text when a name does not say what a
            document is.
        dataroom_files: Most files looked at in one folder.
        dataroom_read_chars: How much of a file's start is read to tell what it is.
        dataroom_model_files: Most files whose section the model has to decide.
        dataroom_checklist: What an investor data room holds: each section, and in it each
            document with the words that show a file is that document.
        audio_suffixes: File types that need transcribing before notes can be made.
        text_suffixes: File types that already are a transcript.
        transcribe_command: Program that turns an audio file into text on its standard output;
            ``{audio}`` stands for the file. Empty: audio cannot be transcribed.
    """

    enabled: bool = True
    output_dir: str = ""
    approval_seconds: int = 3600
    history: int = 50
    chunk_chars: int = 6000
    page_chars: int = 5000
    max_rows: int = 150
    discovery_queries: int = 8
    discovery_pages: int = 12
    contacts_per_company: int = 3
    contact_roles: int = 4
    contacts_listed: int = 14
    role_filler_words: tuple[str, ...] = (
        "head", "the", "and", "for", "vice", "president", "director", "manager", "chief",
        "officer", "lead", "senior", "global", "group", "team", "junior", "associate",
    )  # fmt: skip
    save_every: int = 5
    linkedin: LinkedInSettings = field(default_factory=LinkedInSettings)
    discovery_skip_hosts: tuple[str, ...] = ("wikipedia.org", "wikidata.org", "wikimedia.org")
    linkedin_batch: int = 10
    company_name_words: int = 6
    email_patterns: tuple[str, ...] = (
        "first.last", "f.last", "firstlast", "flast", "first", "last", "first_last", "last.first",
        "first-last",
    )  # fmt: skip
    email_max_probes: int = 8
    smtp_probe: bool = True
    smtp_timeout: float = 8.0
    smtp_pause_seconds: float = 1.0
    smtp_from: str = ""
    smtp_helo: str = ""
    smtp_missing_pattern: str = (
        r"user unknown|unknown user|no such (?:user|recipient|mailbox)|does not exist|"
        r"recipient (?:address )?rejected|mailbox (?:unavailable|not found)|invalid (?:mailbox|"
        r"recipient|address)|address rejected|not (?:a )?valid|unrouteable|5\.1\.[01]"
    )
    team_enabled: bool = True
    team_members_per_lead: int = 3
    about_chars: int = 1500
    fit_min_chars: int = 60
    lead_score_weights: Mapping[str, int] = field(
        default_factory=lambda: {
            "person": 15, "strong": 20, "check": 8, "lead": 10, "email_found": 25,
            "email_guess_ok": 12, "email_guess_unknown": 6, "phone": 5, "linkedin": 5,
            "fit": 15, "website": 5, "email_verified": 25,
        }
    )  # fmt: skip
    leads_repeat_pattern: str = (
        r"\b(?:including|include|repeat|re-?run|same)\b.{0,40}\b(?:previous|earlier|before|last|old|"
        r"already|same)\b"
    )
    leads_more_queries: int = 6
    email_pages: int = 8
    email_paths: tuple[str, ...] = (
        "", "kontakt", "contact", "impressum", "imprint", "team", "about", "ueber-uns",
        "about-us", "unternehmen",
    )  # fmt: skip
    generic_emails: tuple[str, ...] = (
        "info", "kontakt", "contact", "office", "mail", "hello", "hallo", "sales", "vertrieb",
        "support", "service", "hr", "jobs", "karriere", "career", "careers", "press", "presse",
        "marketing", "team", "admin", "post", "empfang", "bewerbung", "datenschutz", "privacy",
        "legal", "impressum", "welcome", "enquiries", "inquiries", "webmaster", "einkauf",
    )  # fmt: skip
    directory_hosts: tuple[str, ...] = (
        "linkedin.com", "xing.com", "northdata.de", "crunchbase.com", "wikipedia.org",
        "facebook.com", "instagram.com", "twitter.com", "x.com", "kompass.com", "firmenwissen.de",
        "dnb.com", "zoominfo.com", "glassdoor.com", "indeed.com", "kununu.com", "yelp.com",
        "wlw.de", "europages.com", "f6s.com", "pitchbook.com", "bloomberg.com", "reuters.com",
    )  # fmt: skip
    action_similarity: float = 0.85
    max_parallel_tasks: int = 2
    chat_first_seconds: int = 180
    interactive_kinds: tuple[str, ...] = ("reply", "compose")
    model_seconds: int = 240
    model_tries: int = 2
    model_backoff_seconds: float = 1.5
    max_failures_in_a_row: int = 6
    notes_title: str = "Data Room"
    profile_pages: int = 2
    market_sections: tuple[str, ...] = (
        "Market overview: size, growth and the main segments",
        "Competitive landscape: who leads, who is rising, how they position themselves",
        "Gaps and opportunities: what customers are not served well",
        "Recommended strategy: where to compete and what to do first",
    )
    mail_sent_tool: str = "list-mail-folder-messages"
    mail_inbox_tool: str = "list-mail-messages"
    mail_draft_tool: str = "create-draft-email"
    mail_reply_all_tool: str = "create-reply-all-draft"
    mail_reply_all_pattern: str = (
        r"\b(?:reply[- ]all|answer (?:to )?(?:everyone|all)|respond to (?:everyone|all)|"
        r"reply to (?:everyone|all)|antworte? (?:an )?alle[nm]?|allen antworten)\b"
    )
    mail_inbox_folder: str = "inbox"
    mail_reply_tool: str = "create-reply-draft"
    mail_update_tool: str = "update-mail-message"
    mail_get_tool: str = "get-mail-message"
    reply_recent_messages: int = 40
    reply_body_chars: int = 4000
    reply_thread_chars: int = 1500
    reply_style_samples: int = 3
    mail_quote_pattern: str = (
        r"^\s*(?:-{2,}\s*(?:original message|urspr\u00fcngliche nachricht|forwarded message)|"
        r"_{5,}\s*$|"
        r"(?:from|von|de|da|sent|gesendet|date|datum)\s*:\s*\S|on .{5,200} wrote:\s*$|"
        r"am .{5,200} schrieb .{0,100}:\s*$|>)"
    )
    reply_screen_chars: int = 9000
    notes_page_tool: str = "notion-create-pages"
    notes_where_options: int = 8
    notes_where_queries: tuple[str, ...] = ("fundraising", "investors", "company")
    notes_where_pattern: str = (
        r"[\"\u201c']([^\"\u201d']{2,60})[\"\u201d']|\b(?:called|named|titled)\s+([^\n.,;]{2,60})"
    )
    notes_where_tries: int = 3
    notion_search_tool: str = "notion-search"
    notion_pages: int = 60
    mail_scan: int = 200
    followup_days: int = 42
    followup_period_pattern: str = (
        r"\b(?:\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|last|past|this)\s+"
        r"(?:days?|weeks?|months?|tage?n?|wochen?|monate?n?)\b|\b(?:today|yesterday|heute|gestern)\b"
    )
    mail_unread_pattern: str = r"\b(?:unread|not (?:yet )?read|ungelesen\w*)\b"
    followup_sent_words: str = (
        r"\b(?:contacted|wrote to|written to|sent to|emailed|e-mailed|reached out|outreach|"
        r"pitched|we wrote|i wrote|we sent|i sent|who (?:have not|haven'?t|did not|didn'?t|"
        r"has not|hasn'?t|never) (?:respond|reply|replied|answer))"
    )
    automated_subjects: str = (
        r"^\s*(?:(?:re|fw|fwd|aw|wg):\s*)*(?:accepted|declined|tentatively accepted|tentative|"
        r"canceled|cancelled|updated invitation|invitation|automatic reply|auto-?reply|"
        r"out of office|undeliverable|delivery status|read:|zugesagt|abgelehnt|abgesagt|"
        r"vorl\u00e4ufig|automatische antwort|abwesenheit)\b"
    )
    automated_senders: str = (
        r"(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|mailer[-_.]?daemon|postmaster|"
        r"newsletter|bounce|alerts?|digest|updates?@|news@|marketing@|billing@|invoices?@|"
        r"@(?:[\w-]+\.)*(?:mailchimp|sendgrid|amazonses|mailgun|sparkpost|hubspotemail|"
        r"mandrillapp|constantcontact|substack|linkedin|facebookmail|calendly|zoom)\.)"
    )
    bulk_preview: str = (
        r"unsubscribe|abmelden|abbestellen|view (?:this )?(?:email )?in (?:your )?browser|"
        r"im browser (?:anzeigen|ansehen)|manage (?:your )?(?:email )?preferences|"
        r"\bnewsletter\b|\bwebinar\b|\d{1,2} ?% (?:off|discount|rabatt)|\bpromo(?:tion)? code\b|"
        r"limited[- ]time offer|black friday|cyber (?:deal|monday)|\bgutschein\b"
    )
    max_followups: int = 25
    followup_batch: int = 15
    dataroom_suffixes: tuple[str, ...] = (".txt", ".md", ".pdf", ".csv", ".json")
    dataroom_files: int = 1500
    dataroom_read_chars: int = 600
    dataroom_model_files: int = 60
    dataroom_checklist: Checklist = field(
        default_factory=lambda: {
            "Corporate": {
                "Certificate of incorporation": ("incorporation", "articles", "handelsregister"),
                "Shareholder agreement": ("shareholder", "sha ", "gesellschaftervertrag"),
                "Board and shareholder minutes": ("minutes", "resolution", "protokoll"),
            },
            "Financials": {
                "Annual accounts": ("annual", "balance sheet", "jahresabschluss"),
                "Financial model": ("financial model", "forecast", "projections"),
                "Monthly management accounts": ("management accounts", "p&l", "profit and loss"),
                "Burn and runway": ("burn", "runway", "cash flow"),
            },
            "Cap table and funding": {
                "Cap table": ("cap table", "captable", "fully diluted"),
                "Past financing documents": ("term sheet", "safe", "convertible", "spa "),
                "ESOP plan": ("esop", "vsop", "option plan"),
            },
            "Legal": {
                "Customer contracts": ("customer contract", "master services", "msa"),
                "Supplier and partner contracts": ("supplier", "partner agreement", "reseller"),
                "Litigation and compliance": ("litigation", "compliance", "gdpr", "dpa"),
            },
            "Intellectual property": {
                "Patents and trademarks": ("patent", "trademark", "ip assignment"),
                "Open-source and licences": ("licence", "license", "open source"),
            },
            "Product and technology": {
                "Product overview": ("product", "roadmap", "architecture"),
                "Security and data protection": ("security", "penetration", "iso 27001", "soc 2"),
            },
            "Team": {
                "Org chart and key hires": ("org chart", "organisation", "organization", "team"),
                "Employment contracts": ("employment", "arbeitsvertrag", "contractor"),
            },
            "Market and customers": {
                "Market analysis": ("market", "competitor", "landscape"),
                "Customer list and pipeline": ("customer list", "pipeline", "crm", "arr"),
            },
            "Fundraising materials": {
                "Pitch deck": ("pitch", "deck", "investor presentation"),
                "Executive summary or one-pager": ("one-pager", "one pager", "executive summary"),
            },
        }
    )
    audio_suffixes: tuple[str, ...] = (".m4a", ".mp3", ".wav", ".aac", ".mp4", ".mov")
    text_suffixes: tuple[str, ...] = (".txt", ".md", ".vtt", ".srt")
    transcribe_command: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Check the limits.

        Raises:
            ConfigError: If a limit is not positive.
        """
        limits = (
            self.approval_seconds, self.chunk_chars, self.max_rows, self.mail_scan,
            self.max_parallel_tasks, self.model_seconds, self.model_tries,
            self.contacts_per_company, self.save_every,
        )  # fmt: skip
        if min(limits) <= 0:
            raise ConfigError("task limits must be positive")


@dataclass(frozen=True)
class SiaConfig:
    """Top-level configuration.

    Attributes:
        model: Default model as ``provider:model-name``, e.g. ``ollama:qwen3:8b``.
        ollama: Ollama-specific settings.
        prompts: Prompts and tool descriptions.
        cli: Text shown by the CLI.
        log: Logging settings.
        server: Settings for the local HTTP server.
        installer: Where ``sia setup`` fetches and installs things.
        web: Web search and page reading.
        system: Tools that open things and control media on the Mac.
        research: The ``research`` tool, which reads pages to answer bigger questions.
        memory: What Sia remembers between conversations.
        screen: What the user was looking at, sent by the Mac app.
        mcp: Connections to other apps through the Model Context Protocol.
        execution: How long an approval lasts and how far it reaches.
        discovery: How the model finds a tool that is not in its list.
        write: Writing into the user's text fields in other apps.
        jobs: Tasks that run in the background: company lists, data rooms, follow-ups, meetings.
        waiting_seconds: How long the reply may be silent before the user is told what is going
            on, then how much longer before the next note. Reading a long prompt takes many
            seconds on a local model, and a spinner alone looks like a hang.
        warmup_message: Throwaway message used to load the model and prime
            Ollama's prompt cache before the user's first message.
    """

    model: str = "ollama:qwen3:8b"
    ollama: OllamaSettings = field(default_factory=OllamaSettings)
    prompts: Prompts = field(default_factory=Prompts)
    cli: CLISettings = field(default_factory=CLISettings)
    log: LogSettings = field(default_factory=LogSettings)
    server: ServerSettings = field(default_factory=ServerSettings)
    installer: InstallerSettings = field(default_factory=InstallerSettings)
    web: WebSettings = field(default_factory=WebSettings)
    system: SystemSettings = field(default_factory=SystemSettings)
    research: ResearchSettings = field(default_factory=ResearchSettings)
    memory: MemorySettings = field(default_factory=MemorySettings)
    screen: ScreenSettings = field(default_factory=ScreenSettings)
    mcp: McpSettings = field(default_factory=McpSettings)
    execution: ExecutionSettings = field(default_factory=ExecutionSettings)
    discovery: DiscoverySettings = field(default_factory=DiscoverySettings)
    write: WriteSettings = field(default_factory=WriteSettings)
    jobs: JobSettings = field(default_factory=JobSettings)
    waiting_seconds: tuple[float, ...] = (2.0, 10.0, 30.0)
    warmup_message: str = "hi"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SiaConfig:
        """Build a config, overriding defaults from ``SIA_*`` variables.

        Recognised variables: ``SIA_MODEL``, ``SIA_OLLAMA_NUM_CTX``,
        ``SIA_OLLAMA_KEEP_ALIVE``, ``SIA_OLLAMA_REASONING``,
        ``SIA_OLLAMA_RESERVED_TOKENS``, ``SIA_LOG_LEVEL``, ``SIA_LOG_FILE``,
        ``SIA_SERVER_PORT``, ``SIA_DATA_DIR``, ``SIA_RELEASE_URL``,
        ``SIA_APP_DIR``, ``SIA_WEB_SEARCH``, ``SIA_SYSTEM_TOOLS``, ``SIA_MEMORY``,
        ``SIA_SCREEN``, ``SIA_MCP`` and ``SIA_SMTP_PROBE``.

        Args:
            env: Variables to read. Defaults to ``os.environ``.

        Returns:
            The resulting configuration.

        Raises:
            ConfigError: If a variable is set to an invalid value.
        """
        reader = EnvReader(os.environ if env is None else env)
        defaults = cls()
        return replace(
            defaults,
            model=reader.text("MODEL", defaults.model),
            ollama=OllamaSettings(
                num_ctx=reader.integer("OLLAMA_NUM_CTX", defaults.ollama.num_ctx),
                keep_alive=reader.text("OLLAMA_KEEP_ALIVE", defaults.ollama.keep_alive),
                reasoning=reader.boolean("OLLAMA_REASONING", defaults.ollama.reasoning),
                reserved_tokens=reader.integer(
                    "OLLAMA_RESERVED_TOKENS", defaults.ollama.reserved_tokens
                ),
            ),
            log=replace(
                defaults.log,
                level=reader.choice("LOG_LEVEL", defaults.log.level, LogSettings.LEVELS),
                file=reader.path("LOG_FILE", defaults.log.file),
            ),
            server=replace(
                defaults.server,
                port=reader.integer("SERVER_PORT", defaults.server.port),
                data_dir=reader.path("DATA_DIR", defaults.server.data_dir),
            ),
            installer=replace(
                defaults.installer,
                release_url=reader.text("RELEASE_URL", defaults.installer.release_url),
                app_dir=reader.path("APP_DIR", defaults.installer.app_dir),
            ),
            web=replace(
                defaults.web,
                enabled=reader.boolean("WEB_SEARCH", defaults.web.enabled),
            ),
            system=replace(
                defaults.system,
                enabled=reader.boolean("SYSTEM_TOOLS", defaults.system.enabled),
            ),
            memory=replace(
                defaults.memory,
                enabled=reader.boolean("MEMORY", defaults.memory.enabled),
            ),
            screen=replace(
                defaults.screen,
                enabled=reader.boolean("SCREEN", defaults.screen.enabled),
            ),
            mcp=replace(
                defaults.mcp,
                enabled=reader.boolean("MCP", defaults.mcp.enabled),
            ),
            jobs=replace(
                defaults.jobs,
                smtp_probe=reader.boolean("SMTP_PROBE", defaults.jobs.smtp_probe),
            ),
        )


class EnvReader:
    """Reads typed ``SIA_*`` values from an environment mapping."""

    PREFIX: ClassVar[str] = "SIA_"
    TRUE_VALUES: ClassVar[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
    FALSE_VALUES: ClassVar[frozenset[str]] = frozenset({"0", "false", "no", "off"})

    def __init__(self, env: Mapping[str, str]) -> None:
        """Create a reader.

        Args:
            env: Mapping of variable names to values.
        """
        self._env = env

    def text(self, name: str, default: str) -> str:
        """Return a string value, or ``default`` when unset or blank."""
        value = self._env.get(self.PREFIX + name, "").strip()
        return value or default

    def integer(self, name: str, default: int) -> int:
        """Return a positive integer value, or ``default`` when unset.

        Raises:
            ConfigError: If the value is not a positive integer.
        """
        raw = self._env.get(self.PREFIX + name, "").strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            raise ConfigError(f"{self.PREFIX}{name} must be an integer, got {raw!r}") from None
        if value <= 0:
            raise ConfigError(f"{self.PREFIX}{name} must be positive, got {value}")
        return value

    def boolean(self, name: str, default: bool) -> bool:
        """Return a boolean value, or ``default`` when unset.

        Raises:
            ConfigError: If the value is not a recognised boolean spelling.
        """
        raw = self._env.get(self.PREFIX + name, "").strip().lower()
        if not raw:
            return default
        if raw in self.TRUE_VALUES:
            return True
        if raw in self.FALSE_VALUES:
            return False
        raise ConfigError(f"{self.PREFIX}{name} must be true or false, got {raw!r}")

    def choice(self, name: str, default: str, choices: Collection[str]) -> str:
        """Return a value from ``choices`` (case-insensitive), or ``default`` when unset.

        Raises:
            ConfigError: If the value is not one of ``choices``.
        """
        raw = self._env.get(self.PREFIX + name, "").strip().upper()
        if not raw:
            return default
        if raw not in choices:
            raise ConfigError(
                f"{self.PREFIX}{name} must be one of {', '.join(choices)}, got {raw!r}"
            )
        return raw

    def path(self, name: str, default: Path | None) -> Path | None:
        """Return a path with ``~`` expanded, or ``default`` when unset or blank."""
        raw = self._env.get(self.PREFIX + name, "").strip()
        return Path(raw).expanduser() if raw else default
