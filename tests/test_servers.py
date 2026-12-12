import pytest

from altdock.errors import ValidationError
from altdock.servers import ShareLink, parse_private_server

CODE = "0123456789abcdef0123456789abcdef"


def test_a_bare_link_code_is_accepted() -> None:
    server = parse_private_server(f"  {CODE} ")
    assert server.link_code == CODE and server.place_id is None


def test_a_private_server_link_gives_the_code_and_the_place() -> None:
    link = f"https://www.roblox.com/games/1234567/My-Game?privateServerLinkCode={CODE}"
    server = parse_private_server(link)
    assert (server.link_code, server.place_id) == (CODE, 1234567)
    no_place = parse_private_server(f"https://roblox.com/?privateServerLinkCode={CODE}")
    assert no_place.place_id is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Paste the private server link"),
        (None, "Paste the private server link"),
        (5, "Paste the private server link"),
        ("short", "roblox.com"),  # 5 characters is not a link code
        ("https://evil.example/games/1?privateServerLinkCode=" + CODE, "roblox.com"),
        ("https://roblox.com.evil.example/games/1?privateServerLinkCode=" + CODE, "roblox.com"),
        ("ftp://www.roblox.com/games/1?privateServerLinkCode=" + CODE, "roblox.com"),
        ("https://www.roblox.com/games/1/Name", "privateServerLinkCode"),
        ("https://www.roblox.com/games/1/Name?privateServerLinkCode=bad!", "privateServerLinkCode"),
        ("https://www.roblox.com/share?code=short&type=Server", "valid code"),
        (
            f"https://www.roblox.com/share?code={CODE}&type=ExperienceInvite",
            "not for a private server",
        ),
        (f"https://www.roblox.com/share?code={CODE}", "not for a private server"),
    ],
)
def test_unusable_links_are_refused_with_a_helpful_message(text: object, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        parse_private_server(text)


def test_a_share_link_is_recognised_so_it_can_be_resolved_online() -> None:
    link = parse_private_server(f"https://www.roblox.com/share?code={CODE}&type=Server")
    assert link == ShareLink(CODE)
    assert parse_private_server(f"https://roblox.com/share/?type=server&code={CODE}") == ShareLink(
        CODE
    )
