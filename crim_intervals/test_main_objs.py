import pytest
from .main_objs import *
from .main_objs import _decode_score_bytes  # private, so not covered by *
from .test_constants import *


def get_crim_model(file):
    root = "https://crimproject.org/mei/"
    return importScore(root + file)


# Small, real pieces (rather than mocks) used for CorpusBase-level sanity tests,
# so those tests exercise real ImportedPiece/music21 behavior instead of the
# hand-rolled duck-typed DummyPiece below.
CORPUS_TEST_FILES = ['CRIM_Model_0001.mei', 'CRIM_Model_0002.mei']


def get_test_corpus():
    return CorpusBase([get_crim_model(file) for file in CORPUS_TEST_FILES])


class DummyPiece:
    def __init__(self, title, composer, notes_df=None, durations_df=None):
        self.metadata = {'title': title, 'composer': composer, 'date': None}
        self._notes_df = notes_df if notes_df is not None else pd.DataFrame({'1': ['C4', 'Rest']}, index=[0, 1])
        self._durations_df = durations_df if durations_df is not None else pd.DataFrame({'1': [1.0, 0.5]}, index=[0, 1])
        self.analyses = {}
        self.file_name = title.lower().replace(' ', '-')
        self.score = type('DummyScore', (), {'highestTime': 1.0})()

    def _getM21ObjsNoTies(self):
        return self._notes_df.copy()

    def _noteRestHelper(self, noteOrRest):
        if noteOrRest == 'Rest':
            return 'Rest'
        return str(noteOrRest)

    def _combineRests(self, col):
        return col.dropna()

    def _combineUnisons(self, col):
        return col.dropna()

    def numberParts(self, df):
        return df

    def _getPartNumberDict(self):
        return {'1': '1'}

    def notes(self, combineRests=True, combineUnisons=False):
        return self._notes_df.copy()

    def _durationHelper(self, col, n):
        col = col.dropna()
        vals = col.index[n:] - col.index[:-n]
        return pd.Series(vals, col.index[:-n])

    def durations(self, df=None, n=1, mask_df=None):
        if df is None:
            return self._durations_df.copy()
        return self._durations_df.copy()

    def final(self):
        return 'C4'


def test_tuple_helpers_convert_between_strings_and_lists():
    assert tuple_to_list(("A", "B", "C")) == ["A", "B", "C"]
    assert tuple_to_list("A, B, C") == ["A", "B", "C"]
    assert tuple_to_string(["A", "B", "C"]) == "A, B, C"
    assert tuple_to_string(("A", "B"), separator="/") == "A/B"


def test_sort_pitch_values_uses_custom_order():
    values = ["E4", "C4", "Rest", "A4"]
    ordered = sort_pitch_values(values, order=["Rest", "C4", "E4", "A4"])
    assert ordered == ["Rest", "C4", "E4", "A4"]


def test_corpus_helpers_expose_basic_corpus_summary_methods():
    corpus = CorpusBase([DummyPiece('One', 'Composer A'), DummyPiece('Two', 'Composer B')])

    notes_df = corpus.notes(combine_rests_choice=False)
    assert isinstance(notes_df, pd.DataFrame)
    assert len(notes_df) >= 2

    weights_df = corpus.note_weights(include_rests=True)
    assert isinstance(weights_df, pd.DataFrame)
    assert {'PitchClass', 'Count', 'Scaled', 'Composer', 'Title'}.issubset(weights_df.columns)

    scaled_df = corpus.note_scaled(include_rests=True)
    assert list(scaled_df.columns) == list(weights_df.columns)
    # DummyPiece has one C4 and one rest
    assert scaled_df.groupby('Title')['Count'].sum().tolist() == [2, 2]


def test_note_scaled_counts_attacks_and_matches_note_weights_columns():
    notes = pd.DataFrame({'1': ['C4', 'C5', 'D4', 'Rest'], '2': ['G3', None, 'C3', 'B-3']},
                         index=[0.0, 4.0, 5.0, 6.0])
    durs = pd.DataFrame({'1': [4.0, 1.0, 1.0, 2.0], '2': [5.0, None, 1.0, 2.0]},
                        index=[0.0, 4.0, 5.0, 6.0])
    piece = DummyPiece('Piece', 'Composer', notes_df=notes, durations_df=durs)

    counts = ImportedPiece.note_scaled(piece, include_final=True)
    # rests dropped by default; octaves stripped in every voice
    assert counts['PitchClass'].tolist() == ['C', 'D', 'G', 'B-']
    assert counts['Count'].tolist() == [3, 1, 1, 1]
    assert counts['Scaled'].sum() == pytest.approx(1.0, abs=1e-3)
    assert (counts['Final'] == 'C').all()

    with_rests = ImportedPiece.note_scaled(piece, include_rests=True)
    assert with_rests['PitchClass'].tolist()[-1] == 'Rest'

    weights = ImportedPiece.note_weights(piece, include_rests=False, include_final=True)
    assert list(weights.columns) == list(counts.columns)


def test_radar_note_plot_accepts_note_scaled_and_legacy_columns():
    from . import visualizations as viz
    corpus = CorpusBase([DummyPiece('One', 'Composer A'), DummyPiece('Two', 'Composer B')])
    fig = viz.radar_note_plot(corpus.note_scaled())
    assert 'Number of Notes' in fig.layout.title.text
    legacy = corpus.note_weights().rename(columns=str.lower).rename(columns={'pitchclass': 'pitch_class'})
    viz.radar_note_plot(legacy, color_grouping='title')


def test_corpus_tools_wrappers_delegate_to_corpus_base_methods():
    """corpus_tools.py functions should be thin wrappers around the merged CorpusBase methods.

    Uses real pieces (via get_test_corpus) rather than DummyPiece: ImportedPiece
    caches intermediate results on self.analyses, and calling a method a second
    time on an already-"warmed" DummyPiece can return a differently-typed (but
    value-equal) result -- a quirk of that particular mock, not of the real
    parsing pipeline. Each comparison below still uses its own freshly-built
    corpus so neither call is warmed by the other.
    """
    from . import corpus_tools

    direct_notes = get_test_corpus().notes(combine_rests_choice=False)
    wrapped_notes = corpus_tools.corpus_notes(get_test_corpus(), combine_rests_choice=False)
    pd.testing.assert_frame_equal(direct_notes, wrapped_notes)

    direct_weights = get_test_corpus().note_weights(include_rests=True)
    wrapped_weights = corpus_tools.corpus_note_weights(get_test_corpus(), include_rests=True)
    pd.testing.assert_frame_equal(direct_weights, wrapped_weights)


def test_note_durs_piece_and_corpus():
    """Known totals from CRIM_Model_0001, and corpus.note_durs collects piece.note_durs."""
    corpus = get_test_corpus()
    piece = corpus.scores[0]

    totals = piece.note_durs(aggregate=True)
    top = totals[totals['Voice'] == '1'].set_index('Notes')['Durs']
    assert top['A'] == 162.0 and top['B-'] == 117.0 and top['C'] == 123.0
    assert (totals['Final'] == 'G').all()

    events = piece.note_durs(pitch_class=False, include_final=False)
    assert list(events.columns) == ['Composer', 'Title', 'Date', 'Voice', 'Notes', 'Durs']
    # every event's duration adds up to the per-voice totals
    assert events['Durs'].sum() == totals['Durs'].sum()

    for kwargs in [{}, {'aggregate': True, 'key_sig': True}]:
        expected = pd.concat([p.note_durs(**kwargs) for p in corpus.scores], ignore_index=True)
        pd.testing.assert_frame_equal(corpus.note_durs(**kwargs), expected)


def test_corpus_key_signatures_smoke():
    """Sanity check that keySignatures()/detailIndex(key_sig=True) work against real pieces."""
    corpus = get_test_corpus()
    for piece in corpus.scores:
        ks = piece.keySignatures()
        assert isinstance(ks, pd.DataFrame)
        assert not ks.empty

        indexed = piece.detailIndex(piece.notes(), key_sig=True)
        assert 'KeySig' in indexed.index.names


def _make_two_part_score_with_key_signatures():
    from music21 import stream, note, key, meter, metadata

    score = stream.Score()
    score.metadata = metadata.Metadata()
    score.metadata.title = 'Key Sig Test'
    score.metadata.composer = 'Tester'

    part1 = stream.Part(id='Soprano')
    part1.append(key.KeySignature(1))
    part1.append(meter.TimeSignature('4/4'))
    part1.append(note.Note('C5', quarterLength=1))
    part1.append(note.Note('D5', quarterLength=1))

    part2 = stream.Part(id='Bass')
    part2.append(key.KeySignature(-2))
    part2.append(meter.TimeSignature('4/4'))
    part2.append(note.Note('C3', quarterLength=1))
    part2.append(note.Note('D3', quarterLength=1))

    score.insert(0, part1)
    score.insert(0, part2)
    return score


def test_key_signatures_and_detail_index_key_sig_flag():
    piece = ImportedPiece(_make_two_part_score_with_key_signatures(), 'test.xml')

    ks = piece.keySignatures()
    assert ks.iloc[0].tolist() == [1, -2]

    indexed = piece.detailIndex(piece.notes(), key_sig=True)
    assert 'KeySig' in indexed.index.names
    # detailIndex reports the prevailing (first part's) key signature, same
    # convention as its existing t_sig/measure columns.
    key_sig_values = indexed.index.get_level_values('KeySig')
    assert set(key_sig_values) == {1.0}


def _one_note_score():
    score = stream.Score()
    part = stream.Part()
    part.append(note.Note('C4', quarterLength=4))
    score.insert(0, part)
    score.metadata = metadata.Metadata()
    return score


def test_date_read_from_date_created():
    # music21 v8+ keeps the date in dateCreated; it used to be ignored because the
    # check looked at metadata.date instead
    score = _one_note_score()
    score.metadata.dateCreated = '1621'
    piece = ImportedPiece(score, 'date_created_test')
    assert piece.metadata['date'] == 1621


def test_date_none_when_score_has_no_date():
    piece = ImportedPiece(_one_note_score(), 'no_date_test')
    assert piece.metadata['date'] is None


def test_get_semi_flat_parts_name():
    """
    Make sure that we could have correct names for each part.
    Somewhat make sure that we could get all parts in the score.
    """
    hardcoded_names = FILES_PART_NAMES
    for i in range(len(TEST_FILES)):
        file = TEST_FILES[i]
        model = get_crim_model(file)
        names = model._getPartNames()
        for j in range(len(hardcoded_names)):
            assert(names[j] == hardcoded_names[i][j])

def test_get_note_rests():
    for i in range(len(TEST_FILES)):
        hardcoded_nr = pd.DataFrame(FILES_NOTE_RESTS[i])
        file = TEST_FILES[i]
        model = get_crim_model(file)
        nr = model.notes()

        for row in hardcoded_nr.index:
            for col in hardcoded_nr.columns:
                assert (hardcoded_nr.loc[row, col] == nr.loc[row, col] or
                        (pd.isna(hardcoded_nr.loc[row, col]) and pd.isna(nr.loc[row, col])))


# TODO: fix this flawed test. You can't dropna from 1 column at a time in a dataframe because they just get filled back in if the missing indecies are in other columns
# def validate_ngrams_last_offsets(model, df, n, how='columnwise', other=None, held='Held',
#                                  exclude=['Rest'], interval_settings=('d', True, True), unit=0):
#     """
#     Objective: Make sure that ngrams' offsets parameter is correct by checking the nrgams
#     grouped by the offsets of the first notes against the nrgams grouped by the offsets
#     of the last notes. If we receive the same ngrams in both cases, then the output is correct
#     """

#     df1 = model.ngrams(df=df, n=n, how=how, other=other, held=held,
#                           exclude=exclude, interval_settings=interval_settings, unit=unit,
#                           offsets='first')

#     df2 = model.ngrams(df=df, n=n, how=how, other=other, held=held,
#                           exclude=exclude, interval_settings=interval_settings, unit=unit,
#                           offsets='last')

#     # compare patterns
#     df1_cols = [df1.iloc[:, i] for i in range(len(df1.columns))]
#     df2_cols = [df1.iloc[:, i] for i in range(len(df2.columns))]

#     # making sure that we would get the same pattern whichever offsets we choose.
#     for i in range(len(df1.columns)):
#         df1_cols[i].dropna(inplace=True)
#         df2_cols[i].dropna(inplace=True)

#         df1_cols[i].reset_index(drop=True)
#         df2_cols[i].reset_index(drop=True)

#         assert (df1_cols[i].equals(df2_cols[i]))


# def test_ngrams_last_offsets():
#     """
#     For a long and short, sampled and not sampled ngrams with different interval
#     settings, test if they output the same ngrams when either offsets='first' and
#     offset='last' is used.
#     """

#     for i in range(len(TEST_FILES)):
#         model = get_crim_model(TEST_FILES[i])
#         mel = model.melodic(kind='q', directed=True, compound=True, unit=0)
#         validate_ngrams_last_offsets(model, mel, 5)

#         # modules mode
#         validate_ngrams_last_offsets(model, df=None, n=10, how='modules')

#         # n=-1 mode
#         validate_ngrams_last_offsets(model, mel, -1)


def test_get_measure():
    """
    Validate measures() by making sure that the measures are the same
    as the hardcoded values for each files
    """

    for i in range(len(TEST_FILES)):
        file = TEST_FILES[i]
        model = get_crim_model(file)

        # check measures
        ms = model.measures()
        hardcoded_ms = pd.DataFrame(TEST_FILES_MS[i])

        for row in hardcoded_ms.index:
            for col in hardcoded_ms.columns:
                assert hardcoded_ms.loc[row, col] == ms.loc[row, col]


def test_get_time_signature():
    """
    Validate timeSignatures by making sure that the time signature are the same
    as the hardcoded values for each files
    """

    for i in range(len(TEST_FILES)):
        model = get_crim_model(TEST_FILES[i])

        # check measures
        ts = model.timeSignatures()
        hardcoded_ts = pd.DataFrame(TEST_FILES_TS[i])

        for row in hardcoded_ts.index:
            for col in hardcoded_ts.columns:
                assert hardcoded_ts.loc[row, col] == ts.loc[row, col]


def test_get_sounding_count():
    """
    Validate soundingCount() by making sure that the sounding count are the same
    as the hardcoded values for each files
    """

    for i in range(len(TEST_FILES)):
        model = get_crim_model(TEST_FILES[i])

        # check measures
        sc = model.soundingCount()
        hardcoded_sc = pd.Series(TEST_FILES_SC[i])

        for row in hardcoded_sc.index:
            assert hardcoded_sc.loc[row] == sc.loc[row]


def interval_settings_helper(df, hardcoded_df):
    for row in hardcoded_df.index:
        for col in hardcoded_df.columns:
            assert (hardcoded_df.loc[row, col] == df.loc[row, col] or
                    (pd.isna(hardcoded_df.loc[row, col]) == pd.isna(df.loc[row, col])))


def test_intervals_settings():
    for i in range(len(TEST_FILES)):
        file = TEST_FILES[i]
        model = get_crim_model(file)

        # harmonic
        harqtt = model.harmonic(kind='q', directed=True, compound=True)
        hardcoded_harqtt = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_QTT[i])
        interval_settings_helper(harqtt, hardcoded_harqtt)

        harqtf = model.harmonic(kind='q', directed=True, compound=False)
        hardcoded_harqtf = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_QTF[i])
        interval_settings_helper(harqtf, hardcoded_harqtf)

        hardtt = model.harmonic(kind='d', directed=True, compound=True)
        hardcoded_hardtt = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_DTT[i])
        interval_settings_helper(hardtt, hardcoded_hardtt)
        hardtf = model.harmonic(kind='d', directed=True, compound=False)
        hardcoded_hardtf = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_DTF[i])
        interval_settings_helper(hardtf, hardcoded_hardtf)
        hardft = model.harmonic(kind='d', directed=False, compound=True)
        hardcoded_hardft = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_DFT[i])
        interval_settings_helper(hardft, hardcoded_hardft)

        harztt = model.harmonic(kind='z', directed=True, compound=True)
        hardcoded_harztt = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_ZTT[i])
        interval_settings_helper(harztt, hardcoded_harztt)

        harctt = model.harmonic(kind='c', directed=True, compound=True)
        hardcoded_harctt = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_CTT[i])
        interval_settings_helper(harctt, hardcoded_harctt)
        harcff = model.harmonic(kind='c', directed=False, compound=False)
        hardcoded_harcff = pd.DataFrame.from_dict(TEST_FILES_HARMONIC_CFF[i])
        interval_settings_helper(harcff, hardcoded_harcff)

        # melodic
        # TODO hardcoded melodic test


def test_ngram_helper_rest_to_rest_boundaries():
    # n=-1 ngrams run from one rest to the next. Phrases that touch the start or
    # end of the column (where shift() yields a missing value) must still count.
    col = pd.Series(['Rest', '4', '5', 'Rest', 'Rest', '3', '2'],
                    index=[0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.5])
    first = ImportedPiece._ngramHelper(col.copy(), -1, [], 'first')
    last = ImportedPiece._ngramHelper(col.copy(), -1, [], 'last')
    both = ImportedPiece._ngramHelper(col.copy(), -1, [], 'both')
    assert first.to_dict() == {1.0: '4, 5', 5.0: '3, 2'}
    assert last.to_dict() == {2.0: '4, 5', 6.5: '3, 2'}
    assert both.to_dict() == {(1.0, 2.0): '4, 5', (5.0, 6.5): '3, 2'}


def test_rest_to_rest_ngrams_and_durations():
    # Regression test: harmonic n=-1 ngrams used to raise IndexError because the
    # final phrase end in each voice pair was missed.
    model = get_crim_model('CRIM_Model_0008.mei')

    mel = model.melodic()
    mel_ngrams = model.ngrams(df=mel, n=-1)
    assert mel_ngrams.notna().any().any()

    mod_ngrams = model.ngrams(n=-1, how='modules')
    assert mod_ngrams.notna().any().any()

    durs = model.durations(n=-1)
    assert durs.notna().any().any()
    # .dropna(): pandas 3's stack() keeps empty cells, which pandas 2 dropped
    assert (durs.stack().dropna() > 0).all()

    # every melodic ngram gets a positive duration
    mel_durs = model.durations(df=mel, n=-1, mask_df=mel_ngrams)
    assert (mel_ngrams.notna() == mel_durs.reindex_like(mel_ngrams).notna()).all().all()
    assert (mel_durs.stack().dropna() > 0).all()


# ---- File encodings (UTF-8, UTF-8 with BOM, UTF-16, Windows-1252) ----
# Files saved on Windows often arrive as UTF-16 or with a byte order mark, which
# importScore used to reject. The metadata uses accented letters so that a wrong
# decoding shows up as garbled text, not just as a failed import.

_ENCODING_MEI = '''<?xml version="1.0" encoding="UTF-8"?>
<mei xmlns="http://www.music-encoding.org/ns/mei" meiversion="4.0.1">
  <meiHead>
    <fileDesc>
      <titleStmt>
        <title>Missa Kraków</title>
        <respStmt><persName role="composer">Józef Bischöf</persName></respStmt>
      </titleStmt>
      <pubStmt/>
    </fileDesc>
  </meiHead>
  <music><body><mdiv><score>
    <scoreDef><staffGrp>
      <staffDef n="1" lines="5" clef.shape="G" clef.line="2" meter.count="4" meter.unit="4"><label>Cantus</label></staffDef>
      <staffDef n="2" lines="5" clef.shape="F" clef.line="4" meter.count="4" meter.unit="4"><label>Bassus</label></staffDef>
    </staffGrp></scoreDef>
    <section>
      <measure n="1">
        <staff n="1"><layer n="1">
          <note pname="c" oct="5" dur="2"><verse n="1"><syl>Kyrié</syl></verse></note>
          <note pname="d" oct="5" dur="2"/>
        </layer></staff>
        <staff n="2"><layer n="1"><note pname="c" oct="3" dur="1"/></layer></staff>
      </measure>
      <measure n="2">
        <staff n="1"><layer n="1"><note pname="e" oct="5" dur="1"/></layer></staff>
        <staff n="2"><layer n="1">
          <note pname="g" oct="3" dur="2"/><note pname="a" oct="3" dur="2"/>
        </layer></staff>
      </measure>
    </section>
  </score></mdiv></body></music>
</mei>
'''

_DECLARATION = re.compile(r'encoding="[^"]*"')


def _encoding_variants(text):
    """The same document as bytes in each encoding a Windows user might send."""
    utf16 = _DECLARATION.sub('encoding="UTF-16"', text, count=1)
    return {
        'utf8': text.encode('utf-8'),
        'utf8_bom': codecs.BOM_UTF8 + text.encode('utf-8'),
        'utf16le_bom': codecs.BOM_UTF16_LE + utf16.encode('utf-16-le'),
        'utf16be_bom': codecs.BOM_UTF16_BE + utf16.encode('utf-16-be'),
        'utf16le_nobom': utf16.encode('utf-16-le'),
        # cp1252 bytes still labelled UTF-8: the usual result of re-saving on Windows
        'cp1252_stale_declaration': text.encode('cp1252'),
        'cp1252_declared': _DECLARATION.sub('encoding="windows-1252"', text, count=1).encode('cp1252'),
    }


def test_decode_score_bytes_handles_each_encoding(capsys):
    text = _ENCODING_MEI
    for label, data in _encoding_variants(text).items():
        decoded = _decode_score_bytes(data, label)
        assert '﻿' not in decoded, label
        assert 'Missa Kraków' in decoded and 'Józef Bischöf' in decoded, label
    printed = capsys.readouterr().out
    # only the cp1252 file mislabelled as UTF-8 gets the warning
    assert printed.count('is not UTF-8') == 1
    assert 'cp1252_stale_declaration' in printed


def test_decode_score_bytes_utf16_keeps_symbols_outside_cp1252():
    text = '<?xml version="1.0" encoding="UTF-16"?><mei><f>♯ ♭ ♮</f></mei>'
    assert _decode_score_bytes(codecs.BOM_UTF16_LE + text.encode('utf-16-le')) == text
    assert _decode_score_bytes(text.encode('utf-16-be')) == text


def test_decode_score_bytes_ignores_stale_utf16_declaration():
    # a file re-saved as UTF-8 that still says UTF-16 is read as UTF-8
    text = '<?xml version="1.0" encoding="UTF-16"?><mei><title>Kraków</title></mei>'
    assert _decode_score_bytes(text.encode('utf-8')) == text


def test_import_mei_in_each_encoding(tmp_path):
    import verovio
    toolkit = verovio.toolkit()
    baseline = None
    for label, data in _encoding_variants(_ENCODING_MEI).items():
        path = tmp_path / f'encoding_{label}.mei'
        path.write_bytes(data)
        piece = importScore(str(path))
        assert piece is not None, label
        assert piece.metadata['title'] == 'Missa Kraków', label
        assert piece.metadata['composer'] == 'Józef Bischöf', label
        notes = piece.notes()
        if baseline is None:
            baseline = notes
        pd.testing.assert_frame_equal(notes, baseline)
        mei_string = piece.analyses['MEIString']
        assert 'Kyrié' in mei_string and '﻿' not in mei_string, label
        assert toolkit.loadData(mei_string), label


def test_import_musicxml_in_each_encoding(tmp_path):
    score = stream.Score()
    score.metadata = metadata.Metadata(title='Missa Kraków', composer='Józef Bischöf')
    for pitches in (['C5', 'D5', 'E5'], ['C3', 'G3', 'A3']):
        part = stream.Part()
        for p in pitches:
            part.append(note.Note(p, quarterLength=2))
        score.insert(0, part)
    written = score.write('musicxml', fp=str(tmp_path / 'source.musicxml'))
    text = open(written, encoding='utf-8').read()

    baseline = None
    for label, data in _encoding_variants(text).items():
        path = tmp_path / f'encoding_{label}.musicxml'
        path.write_bytes(data)
        piece = importScore(str(path))
        assert piece is not None, label
        # metadata.title is not checked: music21 does not pass the MusicXML title
        # through to ImportedPiece, so it falls back to the path whatever the encoding
        text_read = piece.analyses['MEIString']
        assert 'Missa Kraków' in text_read and 'Józef Bischöf' in text_read, label
        assert '﻿' not in text_read, label
        notes = piece.notes()
        if baseline is None:
            baseline = notes
        pd.testing.assert_frame_equal(notes, baseline)
