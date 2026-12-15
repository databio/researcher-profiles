"""Work ids decide which papers a profile already holds, so a changed id
silently duplicates or drops works."""

import pytest

from researcher_profiles.work_keys import work_ids


@pytest.mark.parametrize(
    ("record", "ids"),
    [
        ({"doi": "https://doi.org/10.1000/ABC.def"}, ("doi:10.1000/abc.def",)),
        ({"doi": "doi:10.1000/abc#frag"}, ("doi:10.1000/abc#frag",)),
        ({"openalex_id": "https://openalex.org/W2741809807"}, ("openalex:W2741809807",)),
        ({"pmid": "https://pubmed.ncbi.nlm.nih.gov/12345678/"}, ("pmid:12345678",)),
        ({"pmid": 12345678}, ("pmid:12345678",)),
        ({"pmid": "PMC7654321"}, ()),
        (
            {"pmid": "PMID: 42", "openalex_id": "W9", "doi": "10.1/X"},
            ("doi:10.1/x", "openalex:W9", "pmid:42"),
        ),
        ({"name": "Untitled", "doi": ""}, ()),
    ],
)
def test_work_ids(record, ids):
    assert work_ids(record) == ids
