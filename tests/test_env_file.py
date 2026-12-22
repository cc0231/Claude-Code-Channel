from env_file import read_env_file


def test_missing_file_is_empty(tmp_path):
    assert read_env_file(tmp_path / ".env") == {}


def test_reads_values_and_skips_comments_and_blank_lines(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# note=1\n\nA=one\nexport B=\"two=2\"\nC = 'three'\nbroken\n", encoding="utf-8")
    assert read_env_file(env_file) == {"A": "one", "B": "two=2", "C": "three"}


def test_ignores_byte_order_mark(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("A=one\n", encoding="utf-8-sig")
    assert read_env_file(env_file) == {"A": "one"}
