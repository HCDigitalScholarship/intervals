from music21 import *
# httpx appears to be faster than requests, will fit better with an async version
import httpx
from pathlib import Path
import pandas as pd
import numpy as np
import xml.etree.ElementTree as ET
import codecs
from itertools import combinations
from itertools import combinations_with_replacement as cwr
from more_itertools import consecutive_groups
import os
import re
import collections
from collections import Counter
import verovio
import seaborn as sns
import matplotlib.pyplot as plt
import matplotlib.cm as cm
import matplotlib.patches as mpatches
import matplotlib.lines as mlines
import plotly.express as px
from glob import glob
from IPython.display import display, SVG, HTML
import json
import functools
import inspect
import urllib.parse
import uuid
from fractions import Fraction
from .sorting_lists import (
    pitch_class_order,
    pitch_class_order_no_rests,
    pitch_class_order_with_rests,
    pitch_order,
    recta_order,
    sort_pitch_values,
    standardize_note,
    extract_letter,
    tuple_to_list,
    tuple_to_string,
    _MASS_MOVEMENTS,
    _RANGE_REFERENCE_BY_FINAL,
    species_four_five_dict,
    species_octave_dict,
    species_intervals_list,
    species_octave_order,
    HIGHLIGHT_COLOR,
)
main_objs_dir = os.path.dirname(os.path.abspath(__file__))

MEINSURI = 'http://www.music-encoding.org/ns/mei'
MEINS = '{%s}' % MEINSURI
suppliedPattern = re.compile(r"<supplied.*?(<accid.*?\/>).*?<\/supplied>", flags=re.DOTALL)
datePattern = re.compile(r'date isodate="(1\d*)')

accepted_filetypes = ('mei', 'mid', 'midi', 'abc', 'xml', 'musicxml')
# score files read and decoded here (rather than by music21) so that UTF-16,
# BOMs and Windows-1252 are handled; see _decode_score_bytes
text_filetypes = ('mei', 'xml', 'musicxml')
pathDict = {}

# Byte order marks, longest first: the UTF-32 LE mark begins with the UTF-16 LE one.
_BOMS = ((codecs.BOM_UTF32_LE, 'utf-32-le'), (codecs.BOM_UTF32_BE, 'utf-32-be'),
         (codecs.BOM_UTF8, 'utf-8'),
         (codecs.BOM_UTF16_LE, 'utf-16-le'), (codecs.BOM_UTF16_BE, 'utf-16-be'))
_xmlDeclEncoding = re.compile(rb'^\s*<\?xml[^>]*?encoding\s*=\s*["\']([A-Za-z0-9._-]+)["\']')

def _decode_score_bytes(data, source='this file'):
    """
    Return the text of an MEI or MusicXML file given as bytes, working out its
    encoding (files saved on Windows are often UTF-16 or UTF-8 with a byte
    order mark, or Windows-1252). In order: a byte order mark; UTF-16 without
    one (the file starts with '<' and a zero byte); the encoding named in the
    XML declaration; UTF-8; then Windows-1252 (cp1252), with a printed note
    that the file is not UTF-8. Any byte order mark is removed from the text.
    """
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            return data[len(bom):].decode(encoding).lstrip('﻿')
    if data[:2] == b'<\x00':
        return data.decode('utf-16-le').lstrip('﻿')
    if data[:2] == b'\x00<':
        return data.decode('utf-16-be').lstrip('﻿')
    declared = _xmlDeclEncoding.match(data[:300])
    if declared:
        try:
            encoding = codecs.lookup(declared.group(1).decode('ascii')).name
        except LookupError:
            encoding = None
        # A UTF-16 or UTF-32 file would have been caught above, so a declaration
        # naming one is out of date (the file was re-saved in another encoding).
        if encoding and not encoding.startswith(('utf-8', 'utf-16', 'utf-32')):
            try:
                return data.decode(encoding).lstrip('﻿')
            except UnicodeDecodeError:
                pass
    try:
        return data.decode('utf-8').lstrip('﻿')
    except UnicodeDecodeError:
        pass
    try:
        text = data.decode('cp1252')
        name = 'Windows-1252 (cp1252)'
    except UnicodeDecodeError:  # bytes that cp1252 leaves undefined
        text = data.decode('latin-1')
        name = 'Latin-1'
    print('Note: {} is not UTF-8, so it was read as {}. Check accented letters '
          'and symbols in titles and lyrics.'.format(str(source)[:180], name))
    return text.lstrip('﻿')

_directedNameMemos = {}  
def _directed_name_from_note_strings(note1, note2):
    key = (note1.nameWithOctave, note2.nameWithOctave)
    if key not in _directedNameMemos:
        ret = interval.Interval(note1, note2).directedName
        _directedNameMemos[key] = ret
        return ret
    else:
        return _directedNameMemos[key]

# An extension of the music21 note class with more information easily accessible
def importScore(path, recurse=False, verbose=False):
    """
    Import piece or group of pieces and return an `ImportedPiece` or `CorpusBase` object respectively.
    Return None if there is an error. This function accepts piece urls, and local paths. A list of
    the accepted file formats can be found in the accepted_filetypes tuple. This function also
    accepts directories and will import all the score files within a passed directory. Set
    `recurse=True (default False) to import all score files from the passed directory *and* those
    of all subdirectories. Set `verbose=True` (default False) to print out confirmation of import
    success for each piece. If any errors are encountered, these issues will be printed out
    regardless of verbose setting.
    """
    if os.path.isdir(path):
        files = os.listdir(path)
        files = [os.path.join(path, file) for file in files]
        scores = []
        for file in files:
            if os.path.isdir(file) and recurse:
                score_list = importScore(file, recurse, verbose)
                if score_list is not None and len(score_list.scores):
                    scores.extend(score_list.scores)
            elif os.path.isfile(file):
                score = importScore(file, verbose=verbose)
                if score is not None:
                    scores.append(score)

        if len(scores):
            return CorpusBase(scores)
        elif verbose:
            print('No scores found in this directory: {}'.format(path))
        return

    date = None
    if path in pathDict and verbose:
        print('Previously imported piece detected.')
    else:
        mei_doc = None
        text = None          # the decoded score file, kept for Verovio rendering
        parse_format = None  # None lets music21 work out the format itself
        if path.startswith('http'):
            if verbose:
                print('Downloading remote score...')
            try:
                # decode the bytes ourselves: httpx's .text assumes UTF-8 when
                # the server names no charset, which garbles UTF-16 files
                text = _decode_score_bytes(httpx.get(path).content, path)
                to_import = text
                mei_doc = ET.fromstring(to_import) if path.endswith('.mei') else None
            except:
                print('Error downloading',  str(path) + ', please check',
                      'your url and try again. Continuing to next file.')
                return None
        elif os.path.isfile(path):  # `path` is formatted like a file path
            ending = path.rsplit('.', 1)[1]
            if ending not in accepted_filetypes:
                return None
            if ending in text_filetypes:
                try:
                    with open(path, 'rb') as file:
                        text = _decode_score_bytes(file.read(), path)
                except (OSError, UnicodeDecodeError) as err:
                    print('Error reading {}'.format(path), err, sep='\n')
                    return None
                to_import = text
                if ending == 'mei':
                    try:
                        mei_doc = ET.fromstring(to_import)
                    except ET.ParseError as err:
                        print('Error reading the mei file tree of {}'.format(path), err, sep='\n')
                else:
                    parse_format = 'musicxml'
            else:
                to_import = path
        else: # `path` is actually the string of an entire piece, used for user-supplied piece in streamlit
            to_import = path.lstrip('﻿')  # a byte order mark stops music21 recognising the format
            text = to_import
            if '<mei' in to_import[:1000]: # is an <mei> element in the beginning of the piece?
                try:
                    mei_doc = ET.fromstring(to_import)
                except ET.ParseError as err:
                    print('Error reading this mei file:'.format(path[:200], err, sep='\n'))
        try:
            if mei_doc is not None:
                to_import = re.sub(suppliedPattern, '\\1', to_import)
                _date = re.search(datePattern, to_import)
                if _date:
                    date = int(_date.group(1))
            score = converter.parse(to_import, format=parse_format)
            piece = ImportedPiece(score, path, mei_doc, date)
            if text is not None:  # so _getMEIString needn't read the file again
                piece.analyses['MEIString'] = text
            pathDict[path] = piece
            if verbose:
                print("Successfully imported", path[:180])
        except:
            print("Import of", str(path[:180]), "failed, please check your file, path, or url.")
            return None

    return pathDict[path]

def Crimport(path, recurse=False, verbose=False):
    '''
    Better naming convention for importing single files or directories of files. This is
    an alias for `importScore`. See that method's doc string for instructions.'''
    return importScore(path, recurse, verbose)

def _getCVFTable():
    if 'CVFTable' not in pathDict:
        pathDict['CVFTable'] = pd.read_csv(main_objs_dir + '/data/cadences/CVFLabels.csv', index_col='Ngram')
    return pathDict['CVFTable']

def _getCadenceTable():
    if 'CadenceTable' not in pathDict:
        pathDict['CadenceTable'] = pd.read_csv(main_objs_dir + '/data/cadences/cadenceLabels.csv', index_col=0)
    return pathDict['CadenceTable']


# Analysis settings travel with results in `df.attrs[SETTINGS_KEY]`: a dict of
# {method name: {parameter: value}}, e.g.
#     {'melodic': {'kind': 'd', 'directed': True, 'compound': True},
#      'ngrams': {'n': 4}}
# pandas keeps attrs through filtering, copy, reset_index and through concat
# of results made with the same settings, so a chart can report how its data
# was made. They are not saved by to_csv/to_excel.
SETTINGS_KEY = 'crim_settings'


def get_settings(df):
    """Return the analysis settings recorded on a CRIM Intervals result
    ({method name: {parameter: value}}), or {} if there are none."""
    return dict(getattr(df, 'attrs', {}).get(SETTINGS_KEY, {}))


def _pitch_class_table(piece, values, include_rests, key_sig, include_final):
    """
    Shared final steps of note_scaled and note_weights: turn `values` (a
    Series of counts or durations indexed by pitch class) into one row per
    pitch class with 'Count' and 'Scaled', in pitch-class order, plus the
    piece's metadata (and 'Final'/'KeySig' if requested).
    """
    pc_order = pitch_class_order_with_rests if include_rests else pitch_class_order_no_rests
    table = values.rename_axis('PitchClass').reset_index(name='Count')
    total = table['Count'].sum()
    table['Scaled'] = (table['Count'] / total).round(4) if total else 0.0
    # pitch-class order, with any unexpected spellings kept at the end
    rank = {pc: i for i, pc in enumerate(pc_order)}
    table = (table.assign(_r=table['PitchClass'].map(lambda p: rank.get(p, len(rank))))
                  .sort_values(['_r', 'PitchClass']).drop(columns='_r')
                  .reset_index(drop=True))
    table['Composer'] = piece.metadata['composer']
    table['Title'] = piece.metadata['title']
    if include_final:
        table['Final'] = extract_letter(piece.final())
    if key_sig:
        ks = piece.keySignatures().iloc[:, 0].dropna()
        table['KeySig'] = ks.iloc[0] if len(ks) else None
    return table


def _records_settings(name=None, params=(), inherit=('df',)):
    """
    Decorator for analysis methods: record `params` (as passed, or their
    defaults) under `name` in the attrs of the DataFrame the method returns,
    after any settings already recorded on the DataFrames passed in the
    `inherit` arguments (e.g. the melodic intervals passed to ngrams). With
    name=None the method records nothing of its own and only passes the
    inherited settings on (e.g. detailIndex).
    """
    def decorator(func):
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            res = func(*args, **kwargs)
            if not isinstance(res, pd.DataFrame):
                return res
            try:
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                settings = {}
                for arg in inherit:
                    settings.update(get_settings(bound.arguments.get(arg)))
                settings.update(get_settings(res))
                if name is not None:
                    settings[name] = {p: bound.arguments[p] for p in params}
                if settings:
                    res.attrs = {**res.attrs, SETTINGS_KEY: settings}
            except Exception:
                pass   # recording settings must never break an analysis
            return res
        return wrapper
    return decorator


class ImportedPiece:
    def __init__(self, score, path, mei_doc=None, date=None):
        self.score = score
        self.path = path
        self.file_name = path.rsplit('.', 1)[0].rsplit('/')[-1]
        self.mei_doc = mei_doc
        self.analyses = {'note_list': None}
        title, composer = path, 'Not found'
        if mei_doc is not None:
            title = mei_doc.find('mei:meiHead//mei:titleStmt/mei:title', namespaces={"mei": MEINSURI})
            if title is not None and hasattr(title, 'text'):
                title = re.sub(r'\n', '', title.text).strip()
            composer = mei_doc.find('mei:meiHead//mei:titleStmt//mei:persName[@role="composer"]', namespaces={"mei": MEINSURI})
            if composer is None:  # for mei 3 files
                composer = mei_doc.find('mei:meiHead//mei:titleStmt/mei:composer', namespaces={"mei": MEINSURI})
            if composer is not None and hasattr(composer, 'text'):
                composer = re.sub(r'\n', '', composer.text).strip()
        else:
            if self.score.metadata.title is not None:
                title = self.score.metadata.title
            if self.score.metadata.composer is not None:
                composer = self.score.metadata.composer
        self.metadata = {'title': title, 'composer': composer, 'date': date}
        if not self.metadata['date']:
            if hasattr(self.score.metadata, 'date') and self.score.metadata.date is not None and self.score.metadata.date != 'None':
                self.metadata['date'] = int(self.score.metadata.date[:4])
            elif hasattr(self.score.metadata, 'dateCreated') and self.score.metadata.dateCreated is not None and self.score.metadata.dateCreated != 'None':
            # music21 v8 replaced date with dateCreated and date will be removed in v10;
            # str() because dateCreated can be a music21 date object rather than text
                self.metadata['date'] = int(str(self.score.metadata.dateCreated)[:4])

        self._intervalMethods = {
            # (quality, directed, compound):   function returning the specified type of interval
            # diatonic with quality
            ('q', True, True): ImportedPiece._qualityDirectedCompound,
            ('q', True, False): ImportedPiece._qualityDirectedSimple,
            ('q', False, True): lambda cell: cell.name if hasattr(cell, 'name') else cell,
            ('q', False, False): lambda cell: cell.semiSimpleName if hasattr(cell, 'semiSimpleName') else cell,
            # diatonic interals without quality
            ('d', True, True): lambda cell: cell.directedName[1:] if hasattr(cell, 'directedName') else cell,
            ('d', True, False): ImportedPiece._noQualityDirectedSemiSimple,
            ('d', True, 'simple'): ImportedPiece._noQualityDirectedSimple,
            ('d', False, True): lambda cell: cell.name[1:] if hasattr(cell, 'name') else cell,
            ('d', False, False): lambda cell: cell.semiSimpleName[1:] if hasattr(cell, 'semiSimpleName') else cell,
            # chromatic intervals
            ('c', True, True): lambda cell: str(cell.semitones) if hasattr(cell, 'semitones') else cell,
            ('c', True, False): lambda cell: str(cell.semitones % 12) if hasattr(cell, 'semitones') else cell,
            ('c', False, True): lambda cell: str(abs(cell.semitones)) if hasattr(cell, 'semitones') else cell,
            ('c', False, False): lambda cell: str(abs(cell.semitones) % 12) if hasattr(cell, 'semitones') else cell
        }

    def _getFlatParts(self):
        """
        Return and store flat parts inside a piece using the score attribute.
        """
        if 'FlatParts' not in self.analyses:
            parts = self.score.getElementsByClass(stream.Part)
            self.analyses['FlatParts'] = [part.flatten() for part in parts]
        return self.analyses['FlatParts']

    def pitch_order(self, values, order=None, include_rests=True):
        """Return a list of pitch values sorted by the shared ordering helpers."""
        return sort_pitch_values(values, order=order, include_rests=include_rests)

    def tuple_to_list(self, value, separator=None, cast=None):
        """Convert tuple-like values to a list using the shared helper."""
        return tuple_to_list(value, separator=separator, cast=cast)

    def tuple_to_string(self, value, separator=', '):
        """Convert tuple-like values to a string using the shared helper."""
        return tuple_to_string(value, separator=separator)

    def pitch_class_order(self, include_rests=True):
        """Return the shared pitch-class ordering list."""
        return pitch_class_order_with_rests if include_rests else pitch_class_order_no_rests

    def _getPartNames(self):
        """
        Return flat names inside a piece using the score attribute.
        """
        if 'PartNames' not in self.analyses:
            part_names = []
            name_set = set()
            for i, part in enumerate(self._getFlatParts()):
                name = part.partName or 'Part-' + str(i + 1)
                if name in name_set:
                    name = 'Part-' + str(i + 1)
                elif '_' in name:
                    print('\n*** Warning: it is problematic to have an underscore in a part name so _ was replaced with -. ***\n')
                    name = name.replace('_', '-')
                else:
                    name_set.add(name)
                part_names.append(name)
            self.analyses['PartNames'] = part_names
        return self.analyses['PartNames']

    def _getPartSeries(self):
        if 'PartSeries' not in self.analyses:
            part_series = []
            part_names = self._getPartNames()
            for i, flat_part in enumerate(self._getFlatParts()):
                notesAndRests = flat_part.getElementsByClass(['Note', 'Rest', 'Chord'])
                notesAndRests = [max(noteOrRest.notes) if noteOrRest.isChord else noteOrRest for noteOrRest in notesAndRests]
                ser = pd.Series(notesAndRests, name=part_names[i])
                ser.index = ser.apply(lambda noteOrRest: noteOrRest.offset)
                ser = ser[~ser.index.duplicated()]  # remove multiple events at the same offset in a given part
                part_series.append(ser)
            self.analyses['PartSeries'] = part_series
        return self.analyses['PartSeries']

    def _getPartNumberDict(self):
        '''
        Return a dictionary mapping part names to their numerical position on the staff,
        starting at 1 and counting from the highest voice.'''
        if 'PartNumberDict' not in self.analyses:
            parts = self._getPartNames()
            names2nums = {part: str(i + 1) for i, part in enumerate(parts)}
            self.analyses['PartNumberDict'] = names2nums
        return self.analyses['PartNumberDict']

    def numberParts(self, df):
        '''
        Return the passed df with the part names in the columns replaced with numbers
        where 1 is the highest staff. Works with single parts and multi-part column names.
        Returns a renamed copy; the original df is left unchanged, so use the return value.'''
        _dict = self._getPartNumberDict()
        cols = ['_'.join(_dict.get(part, part) for part in col.split('_')) for col in df.columns]
        res = df.copy()
        res.columns = cols
        return res

    def _getM21Objs(self):
        if 'M21Objs' not in self.analyses:
            part_names = self._getPartNames()
            self.analyses['M21Objs'] = pd.concat(self._getPartSeries(), names=part_names, axis=1, sort=True)
        return self.analyses['M21Objs']

    def _remove_tied(self, noteOrRest):
        if hasattr(noteOrRest, 'tie') and noteOrRest.tie is not None and noteOrRest.tie.type != 'start':
            return np.nan
        return noteOrRest

    def _getM21ObjsNoTies(self):
        if 'M21ObjsNoTies' not in self.analyses:
            df = self._getM21Objs().map(self._remove_tied).dropna(how='all')
            self.analyses['M21ObjsNoTies'] = df
        return self.analyses['M21ObjsNoTies']

    def regularize(self, df, unit=2):
        '''
        Return the passed `pandas.DataFrame` (df) with its observations
        regularized rhythmically. Pass a duration as the `unit` parameter to
        control at what regular distance observations will be made. Durations
        are measured according to the music21 convention where:

        * eighth note = .5
        * quarter note = 1
        * half note = 2
        * whole note = 4

        For example, if you pass a dataframe of the notes and rests of a piece,
        and set `unit` to 4, a new df that records whatever is "sounding" (whether a note or a
        rest) at every regular whole note will be kept, and any intervening
        notes or rests will be removed. A breve would be renotated as two
        whole notes.

        Typical use:

        ```python
        nr = importedPiece.notes()
        nr_reg = importedPiece.regularize(nr, unit=4)
        ```

        Regularization also works with non-integer values. So if you wanted to
        regularize at the swung eighth note, for example, you could set:

        `unit=1/3`
        '''
        spot = df.index[0] * 1000
        end = self.score.highestTime * 1000
        vals = []
        step = unit * 1000
        while spot < end:
            vals.append(spot)
            spot += step
        new_index = pd.Index(vals).map(lambda i: round(i) / 1000)
        res = df.ffill().reindex(new_index, method='pad')
        return res

    def _durationHelper(self, col, n):
        col = col.dropna()
        vals = col.index[n:] - col.index[:-n]
        return pd.Series(vals, col.index[:-n])

    def _maxnDurationHelper(self, _col):
        col = _col.dropna()
        prev = col.shift(1)
        starts = col[(col != 'Rest') & ((prev == 'Rest') | prev.isna())]
        ends = col[(col == 'Rest') & (col.shift(1) != 'Rest')]
        starts.dropna(inplace=True)
        ends.dropna(inplace=True)
        lenStarts = len(starts)
        colDurs = ends.index[-lenStarts:] - starts.index
        # return a new float Series rather than writing the durations into
        # `starts`: under pandas 3 `starts` keeps the notes' strict 'str'
        # dtype, which refuses numbers
        return pd.Series(np.asarray(colDurs, dtype='float64'), index=starts.index)

    def durations(self, df=None, n=1, mask_df=None):
        '''
        If no arguments are passed, return a `pandas.DataFrame` of floats giving
        the duration of notes and rests in each part:

         * 1 = quarternote,
         * 1.5 = a dotted quarter,
         * 4 = a whole note, etc.
       
        If a df is passed, then return a df of the same shape giving the duration 
        of each of the cells of this df.
        
        This is useful if you want to know what the durations of
        something other than single notes and rests, such as the durations of
        intervals. E.g.:

        ```python
        har = importedPiece.harmonic()
        harDur = importedPiece.durations(df=har)
        ```

        The `n` parameter should be an integer greater than zero, or -1. When
        n is a positive integer, it groups together a sliding window of n
        consecutive non-NaN cells in each column.

        If you pass a df, it will sum
        the durations 'Rest' and non-Rest cell, provided they are in the same
        n-sized window. For example, set `n=3` if you wanted to get the durations
        of all 3-event-long pair-wise harmonic events:

        ```python
        har = importedPiece.harmonic()
        dur_3 = importedPiece.durations(df=har, n=3)
        ```

        Setting n to -1 sums the durations of all adjacent non-rest events,
        excluding NaNs. You could use this to find the durations of all melodies
        in a piece. Note that the results of `piece.notes() will be used for the
        `df` parameter if none is provided:

        ```python
        dur = importedPiece.durations(n=-1)
        ```

        You can also pass a `mask_df`, which will serve as a Boolean filter, only
        keeping values at the same indices (i.e. index and columns) as `mask_df.
        This is needed to get the durations of ngrams.

        To get the durations of ngrams, pass the same value of n and the same
        dataframe you passed to `piece.ngrams()` as the `n` and `df` parameters,
        then pass your dataframe of ngrams as the `mask_df`. For example:

        ```python
        har = importedPiece.harmonic()
        mel = importedPiece.melodic()
        _n = 5
        ngrams = importedPiece.ngrams(df=har, other=mel, n=_n)
        ngramDurations = importedPiece.durations(df=har, n=_n, mask_df=ngrams)
        ```
        '''
        if 'Duration' in self.analyses and df is None and n == 1 and mask_df is None:
            return self.analyses['Duration']
        _df = self.notes().copy() if df is None else df.copy()
        highestTime = self.score.highestTime
        _df.loc[highestTime, :] = 'Rest'  # this is just a placeholder
        if n > 0:
            result = _df.apply(self._durationHelper, args=(n,))
            if df is None and n == 1 and mask_df is None:
                self.analyses['Duration'] = result
        else:  # n == -1
            result = _df.apply(self._maxnDurationHelper)
        result = result.astype('float64')
        result.index = result.index.astype('float64')
        if mask_df is not None:
            mask = mask_df.map(lambda cell: True, na_action='ignore')
            result = result[mask]
        return result.dropna(how='all')

    def lyrics(self, strip=True):
        '''
        Return a dataframe of the lyrics associated with each note in the piece.
        If `strip` is `True` (default), then the lyrics will be stripped of leading
        and trailing whitespace and dashes. If `strip` is `False`, then the lyrics will
        be returned as they are in the score. Notes without lyrics are shown as NaN.
        '''
        key = ('Lyrics', strip)
        if key not in self.analyses:
            m21Objs = self._getM21ObjsNoTies()
            if strip:
                df = m21Objs.map(na_action='ignore',
                    func=lambda cell: cell.lyric.strip('\n \t-') if (cell.isNote and cell.lyric) else np.nan )
            else: 
                df = m21Objs.map(na_action='ignore',
                    func=lambda cell: cell.lyric if cell.isNote else np.nan)
            self.analyses[key] = df
        return self.analyses[key]

    def _noteRestHelper(self, noteOrRest):
        if noteOrRest.isRest:
            return 'Rest'
        return noteOrRest.nameWithOctave

    def _combineRests(self, col):
        col = col.dropna()
        return col[(col != 'Rest') | ((col == 'Rest') & (col.shift(1) != 'Rest'))]

    def _combineUnisons(self, col):
        col = col.dropna()
        return col[(col == 'Rest') | (col != col.shift(1))]

    @_records_settings('notes', ('combineRests', 'combineUnisons'), inherit=())
    def notes(self, combineRests=True, combineUnisons=False):
        '''
        Return a table of the notes and rests in the piece. Rests are
        designated with the string "Rest". Notes are shown such that middle C
        is "C4".
        If `combineRests` is `True` (default), non-first consecutive rests will be
        removed, effectively combining consecutive rests in each voice.
        `combineUnisons` works the same way for consecutive attacks on the same
        pitch in a given voice, however, `combineUnisons` defaults to `False`.
        '''
        if 'Notes' not in self.analyses:
            df = self._getM21ObjsNoTies().map(self._noteRestHelper, na_action='ignore')
            self.analyses['Notes'] = df
        ret = self.analyses['Notes'].copy()
        if combineRests:
            ret = ret.apply(self._combineRests)
        if combineUnisons:
            ret = ret.apply(self._combineUnisons)
        return ret

    def _m21Expressions(self):
        '''
        Get all the expressions from music21. This includes fermatas, mordents, etc.
        '''
        if 'm21Expressions' not in self.analyses:
            df = self._getM21ObjsNoTies().map(lambda noteOrRest: noteOrRest.expressions, na_action='ignore')
            self.analyses['m21Expressions'] = df
        return self.analyses['m21Expressions']

    def fermatas(self):
        '''
        Get all the fermatas in a piece. A fermata is designated by a `True` value.
        '''
        if 'Fermatas' not in self.analyses:
            df = self._m21Expressions().map(
                lambda exps: any(isinstance(exp, expressions.Fermata) for exp in exps), na_action='ignore')
            self.analyses['Fermatas'] = df
        return self.analyses['Fermatas']

    def lowLine(self):
        '''
        Return a series that corresponds to the lowest sounding note of the piece at
        any given moment. Attack information cannot be reliably preserved so
        consecutive repeated notes and rests are combined. If all parts have a rest,
        then "Rest" is shown for that stretch of the piece.'''
        if 'LowLine' not in self.analyses:
            # use m21 objects so that you can do comparison with min
            notes = self._getM21ObjsNoTies()
            # you can't compare notes and rests, so replace rests with a really high note
            highNote = note.Note('C9')
            notes = notes.map(lambda n: highNote if n.isRest else n, na_action='ignore')
            notes.ffill(inplace=True)
            lowLine = notes.apply(min, axis=1)
            lowLine = lowLine.apply(lambda n: n.nameWithOctave)
            lowLine.replace('C9', 'Rest', inplace=True)
            lowLine.name = 'Low Line'
            self.analyses['LowLine'] = lowLine[lowLine != lowLine.shift()]
        return self.analyses['LowLine']

    def final(self):
        '''
        Return the final of the piece, defined as the lowest sounding note at
        the end of the piece.'''
        if 'Final' not in self.analyses:
            lowLine = self.lowLine()
            if len(lowLine.index):
                final = lowLine.iat[-1]
            else:
                final = None
            if final == 'Rest' and len(lowLine.index) > 1:
                final = lowLine.iat[-2]
            self.analyses['Final'] = final
        return self.analyses['Final']

    @_records_settings('voice_ranges', ('top_n',), inherit=())
    def voice_ranges(self, top_n=7, number_parts=True, include_final=True):
        """
        Return the range of each voice as used to distinguish modal types:
        the lowest and highest of the `top_n` pitches that take up the most
        time in that voice.

        Taking the extremes of the most prominent pitches (rather than the
        absolute lowest and highest notes) keeps brief excursions from
        distorting the range. Pitches are ordered by sounding pitch (music21
        pitch space), so e.g. B-3 is below B3.

        Composer and title information are added from the source file.

        Parameters
        ----------
        top_n : int, optional (default 7)
            How many of each voice's most prominent pitches (by share of the
            voice's total duration) to consider. Rests count toward the total
            duration but are never chosen as range notes.
        number_parts : bool, optional (default True)
            If True, voices are numbered by staff position ('1' = highest),
            so results can be compared across pieces. If False, part names
            are used.
        include_final : bool, optional (default True)
            If True, add a 'Final' column with the piece's final as a pitch
            class (see ImportedPiece.final).

        Returns
        -------
        pandas.DataFrame
            One row per voice: Composer, Title, Voice, Final (optional),
            LowestNote, HighestNote, Range (e.g. 'D3 to D4'). Pass this (or the output of
            CorpusBase.voice_ranges) to `visualizations.voice_range_chart`.
        """
        memo_key = ('voice_ranges', top_n, number_parts, include_final)
        if memo_key in self.analyses:
            return self.analyses[memo_key].copy()

        notes = self.notes()
        durs = self.durations()
        if number_parts:
            notes = self.numberParts(notes)
            durs = self.numberParts(durs)

        long = pd.DataFrame({'Notes': notes.stack(), 'Durs': durs.stack()}).dropna()
        long['Voice'] = long.index.get_level_values(-1)
        long['Durs'] = long['Durs'].astype(float)
        # sum durations first, then divide, so no per-note rounding creeps in
        totals = long.groupby('Voice')['Durs'].sum()           # includes rests
        pitched = long[long['Notes'] != 'Rest']
        per_note = pitched.groupby(['Voice', 'Notes'])['Durs'].sum().reset_index()
        per_note['Percentage'] = per_note['Durs'] / per_note['Voice'].map(totals) * 100
        top = (per_note.sort_values('Percentage', ascending=False, kind='stable')
                       .groupby('Voice').head(top_n))
        top = top.assign(ps=top['Notes'].map(lambda n: pitch.Pitch(n).ps))

        rows = []
        for voice in notes.columns:                            # score order
            group = top[top['Voice'] == voice]
            if group.empty:
                continue
            low = group.loc[group['ps'].idxmin(), 'Notes']
            high = group.loc[group['ps'].idxmax(), 'Notes']
            rows.append({'Voice': voice, 'LowestNote': low,
                         'HighestNote': high, 'Range': f'{low} to {high}'})
        result = pd.DataFrame(rows, columns=['Voice', 'LowestNote', 'HighestNote', 'Range'])
        if include_final:
            result.insert(1, 'Final', extract_letter(self.final()))
        result.insert(0, 'Composer', self.metadata['composer'])
        result.insert(1, 'Title', self.metadata['title'])
        self.analyses[memo_key] = result
        return result.copy()

    @_records_settings('note_scaled', ('combine_unisons_choice', 'combine_rests_choice', 'include_rests'), inherit=())
    def note_scaled(self,
                    combine_unisons_choice=True,
                    combine_rests_choice=False,
                    include_rests=False,
                    key_sig=False,
                    include_final=False):
        """
        Count how often each pitch class occurs in the piece (summed across all
        voices), with each count also scaled as a proportion of all notes.
        Unlike `note_weights`, which weights pitch classes by duration, this
        counts note attacks: a breve and a semiminim each count once.

        Parameters
        ----------
        combine_unisons_choice : bool, optional (default True)
            Passed to ImportedPiece.notes as `combineUnisons`: if True, repeated
            notes on the same pitch are counted as one.
        combine_rests_choice : bool, optional (default False)
            Passed to ImportedPiece.notes as `combineRests`: if True,
            consecutive rests are counted as one.
        include_rests : bool, optional (default False)
            Whether to count rests as a pitch class (labeled 'Rest'), or drop
            them and scale proportions over sounding notes only.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column with the piece's prevailing key
            signature (music21 .sharps convention: 0 = none, -1 = one flat).
        include_final : bool, optional (default False)
            If True, add a 'Final' column with the piece's final (pitch class).

        Returns
        -------
        pandas.DataFrame
            One row per pitch class, in pitch-class order, with columns
            'PitchClass' (music21 spelling, e.g. 'B-'), 'Count' (number of
            notes), 'Scaled' (proportion of the total, 0 to 1), 'Composer',
            'Title' (and 'Final'/'KeySig' if requested). Since the columns
            match those of `note_weights`, this can also be passed to
            `visualizations.radar_note_plot`.

        Examples
        --------
        >>> counts = piece.note_scaled()
        >>> radar_note_plot(counts)
        """
        memo_key = ('NoteScaled', combine_unisons_choice, combine_rests_choice,
                    include_rests, key_sig, include_final)
        if memo_key in self.analyses:
            return self.analyses[memo_key].copy()
        nr = self.notes(combineRests=combine_rests_choice, combineUnisons=combine_unisons_choice)
        pcs = nr.stack().map(lambda v: extract_letter(v, include_rests=include_rests)).dropna()
        counts = _pitch_class_table(self, pcs.value_counts(), include_rests, key_sig, include_final)
        self.analyses[memo_key] = counts
        return counts.copy()

    @_records_settings('note_weights', ('include_rests',), inherit=())
    def note_weights(self, include_rests=True, key_sig=False, include_final=False):
        """
        Weight each pitch class by its total duration in the piece: how much of
        the piece's time (summed across all voices) is spent on C, D, E-, ...

        Parameters
        ----------
        include_rests : bool, optional (default True)
            Whether to count rests as a pitch class (labeled 'Rest'), or drop
            them and scale proportions over sounding notes only.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column with the piece's prevailing key
            signature (music21 .sharps convention: 0 = none, -1 = one flat).
        include_final : bool, optional (default False)
            If True, add a 'Final' column with the piece's final (pitch class).

        Returns
        -------
        pandas.DataFrame
            One row per pitch class, in pitch-class order, with columns
            'PitchClass' (music21 spelling, e.g. 'B-'), 'Count' (summed
            duration in quarter notes), 'Scaled' (proportion of the total,
            0 to 1), 'Composer', 'Title' (and 'Final'/'KeySig' if requested).
            Pass this to `visualizations.radar_note_plot`.

        Examples
        --------
        >>> weights = piece.note_weights(include_rests=False)
        >>> radar_note_plot(weights)
        """
        memo_key = ('NoteWeights', include_rests, key_sig, include_final)
        if memo_key in self.analyses:
            return self.analyses[memo_key].copy()
        nr = self.notes()
        # align each note with its own duration by (offset, voice)
        pairs = pd.concat([nr.stack(), self.durations(df=nr).stack()], axis=1,
                          keys=['note', 'dur']).dropna()
        pairs['pc'] = pairs['note'].map(lambda v: extract_letter(v, include_rests=include_rests))
        pairs = pairs.dropna(subset=['pc'])
        durs = pairs.groupby('pc')['dur'].sum().astype(float)
        weights = _pitch_class_table(self, durs, include_rests, key_sig, include_final)
        self.analyses[memo_key] = weights
        return weights.copy()

    @_records_settings('note_durs', ('pitch_class', 'aggregate'), inherit=())
    def note_durs(self, pitch_class=True, aggregate=False, key_sig=False, include_final=True):
        """
        List the duration of every note and rest in the piece, voice by voice,
        or (with aggregate=True) the total duration of each pitch in each voice.

        Parameters
        ----------
        pitch_class : bool, optional (default True)
            If True, the 'Notes' column holds pitch classes (octave stripped
            via extract_letter, e.g. 'B-'); if False, full note names with
            octave (e.g. 'B-3'). Rests are labeled 'Rest' either way.
        aggregate : bool, optional (default False)
            If False, one row per note or rest, with 'Durs' giving that
            event's duration. If True, one row per voice and pitch, with
            'Durs' giving the total duration of that pitch in that voice.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column with the piece's prevailing key
            signature (music21 .sharps convention: 0 = none, -1 = one flat).
        include_final : bool, optional (default True)
            If True, add a 'Final' column with the piece's final (pitch class).

        Returns
        -------
        pandas.DataFrame
            Columns: Composer, Title, Date, Voice, Notes, Durs (in quarter
            notes), plus 'Final' and/or 'KeySig' if requested. Voices are
            numbered by staff position ('1' = highest), so results can be
            compared across pieces. Same columns as `CorpusBase.note_durs`.

        Examples
        --------
        >>> piece.note_durs(aggregate=True)
        """
        memo_key = ('NoteDurs', pitch_class, aggregate, key_sig, include_final)
        if memo_key in self.analyses:
            return self.analyses[memo_key].copy()
        nr = self.notes()
        notes = self.numberParts(nr)
        durs = self.numberParts(self.durations(df=nr))
        # align each note with its own duration by (offset, voice)
        long = (pd.concat([notes.stack(), durs.stack()], axis=1, keys=['Notes', 'Durs'])
                  .dropna().reset_index())
        long = long.rename(columns={long.columns[1]: 'Voice'}).drop(columns=long.columns[0])
        # voice by voice (score order), then in time order within each voice
        voice_rank = {v: i for i, v in enumerate(notes.columns)}
        long = (long.assign(_r=long['Voice'].map(voice_rank))
                    .sort_values('_r', kind='stable').drop(columns='_r'))
        if pitch_class:
            long['Notes'] = long['Notes'].map(extract_letter)
        long['Durs'] = long['Durs'].astype(float)
        long.insert(0, 'Composer', self.metadata['composer'])
        long.insert(1, 'Title', self.metadata['title'])
        long.insert(2, 'Date', self.metadata.get('date'))
        if include_final:
            long['Final'] = extract_letter(self.final())
        if key_sig:
            ks = self.keySignatures().iloc[:, 0].dropna()
            long['KeySig'] = ks.iloc[0] if len(ks) else None
        if aggregate:
            group_cols = [col for col in ['Composer', 'Title', 'Date', 'Voice', 'Notes', 'KeySig', 'Final']
                          if col in long.columns]
            # dropna=False: 'Date' is commonly None, and groupby drops all-NaN
            # key rows by default, which would otherwise silently empty the result.
            long = long.groupby(group_cols, as_index=False, dropna=False)['Durs'].sum()
        long = long.reset_index(drop=True)
        self.analyses[memo_key] = long
        return long.copy()

    # the mel species method.  the various lists are imported from sorting_lists.py

    @_records_settings('melodic_species', ('limit_to_entries',), inherit=())
    def melodic_species(self, limit_to_entries=True,
                    species_intervals=species_intervals_list, 
                    four_five_dict = species_four_five_dict, 
                    octave_dict = species_octave_dict):
        
        '''This function finds and classifies melodic leaps according to the octave
        they serve to articulate.  It first finds directed diatonic melodic intervals, 
        recording both the starting note and the interval that leads away from it (for example C_5). 
        These intervals are in turn mapped onto the octave species they help to articulate 
        (for example C_5 and G_4 would help to articulate the CGC octave type.)

        Parameters
        ----------
        limit_to_entries : bool, default True
            If True, only intervals that begin a melodic entry are kept: those at
            the start of the piece, after a rest, or after a fermata (via
            `self.entries()`).  This focuses the results on the opening gestures
            of phrases, where modal and tonal identity is most clearly stated.
            If False, every qualifying interval in every voice is kept.

        species_intervals : list of str, default species_intervals_list
            The directed diatonic melodic intervals to keep, written as returned by
            `piece.melodic(kind='d')` (for example '5', '-5', '4', '-4', '8', '-8').
            Ascending intervals are positive and descending intervals are negative.
            All other intervals are discarded.

        four_five_dict : dict, default species_four_five_dict
            Maps each combined note-and-interval label (for example 'C_5' or 'G_-4')
            to the fourth or fifth species it outlines.  Fills the 'Species' column.
            This dict is defined in the sorting_lists.py file but a custom dict could be passed here.

        octave_dict : dict, default species_octave_dict
            Maps each fourth or fifth species (the values of `four_five_dict`) to
            the octave species it helps articulate (for example 'CGC').  Fills the
            'Octave' column.  This dict is defined in the sorting_lists.py file
            but a custom dict could be passed here.

        Returns
        -------
        pandas.DataFrame
            A long-format table with one row per qualifying interval and these columns:
            'Composer', 'Title' : piece metadata
            'Measure'           : measure number
            'Beat'              : beat within the measure
            'Progress'          : position in the piece, from 0 to 1
            'System'            : the key signature at the start of the first staff,
                                using music21's `.sharps` convention (0 = none,
                                -1 = one flat, 1 = one sharp, etc.)
            'Final'             : the pitch class of the lowest sounding note at the
                                end of the piece (music21 spelling, e.g. 'G' or 'B-')
            'Voice'             : voice number as a string (1 = highest staff)
            'Interval'          : the combined starting note and interval (for example 'C_5'
                                or 'B-_4'), with pitches in music21 spelling
            'Species'           : the fourth or fifth species from `four_five_dict`
                                (NaN if the label is not in the dict)
            'Octave'            : the octave species from `octave_dict`
                                (NaN if the species is not in the dict)


        Examples
        --------
        >>> piece = importScore('https://crimproject.org/mei/CRIM_Model_0008.mei')
        >>> species_df = piece.melodic_species() # this accepts defaults
        >>> species_df['Octave'].value_counts()

        >>> piece = importScore('https://crimproject.org/mei/CRIM_Model_0008.mei')
        >>> species_df = piece.melodic_species(limit_to_entries=True, 
                    species_intervals=species_intervals_list, 
                    four_five_dict = species_four_five_dict, 
                    octave_dict = species_octave_dict) # these are defaults, but could be customized
        >>> species_df['Octave'].value_counts()

        Notes
        -----
        Pitch names are stripped of octave numbers (via `extract_letter`)
        before being combined with the interval.  So C4 and C5 both appear as 'C',
        which means the classification depends on pitch class, not register.
        Accidentals are kept, so B-4 appears as 'B-' and is classified separately
        from B.

        Pitches in the 'Final' and 'Interval' columns use music21 spelling
        ('B-', 'E-', 'F#'), while the 'Octave' labels from the default
        `octave_dict` use 'b' for flats (for example 'BbFBb', 'EbBbEb').
        '''

        # get notes and melodic intervals
        notes = self.notes()

        # strip octave digits but keep accidentals (B-4 -> B-); helper is in sorting_lists.py
        notes = notes.map(extract_letter)
        notes_numb = self.numberParts(df=notes)
        mel = self.melodic(kind='d', end=False)
        mel_numb = self.numberParts(df=mel)

        # entry limit logic
        if limit_to_entries:
            mel_numb = self.entries(mel_numb)

        # keep only the intervals in species_intervals; everything else becomes NaN.
        # (Masking in place keeps the full shape, so the NaNs can mask the notes below.)
        filtered_mel = mel_numb.where(mel_numb.isin(species_intervals))

        # keep only the notes that start a qualifying interval
        # (reindex in case the notes and intervals have different offsets)
        filtered_nr = notes_numb.reindex(filtered_mel.index).where(filtered_mel.notna())

        # force column names to string
        filtered_nr.columns = filtered_nr.columns.astype(str)
        filtered_mel.columns = filtered_mel.columns.astype(str)

        # combine note and interval into labels like 'C_5'; non-qualifying cells stay NaN
        result_df = filtered_nr + '_' + filtered_mel

        # add detail index and metadata.  Also add final and system
        result_df_numbered = self.detailIndex(result_df, measure=True, beat=True, offset=False, progress=True)
        result_df_numbered['Composer'] = self.metadata['composer']
        result_df_numbered['Title'] = self.metadata['title']
        result_df_numbered['Final'] = extract_letter(self.final())
        result_df_numbered['System'] = self.keySignatures().iloc[0,0]
        result_df_numbered = result_df_numbered.reset_index()

        # melt the columns so we have 'voice and interval' as main data
        id_cols = ['Composer', 'Title', 'Measure', 'Beat', 'Progress', 'System', 'Final']
        species_df = pd.melt(
            result_df_numbered,
            id_vars=id_cols,
            var_name='Voice',
            value_name='Interval',
            value_vars=[col for col in result_df_numbered.columns if col not in id_cols]
        )

        # drop time points where nothing qualified
        species_df = species_df.dropna(subset=['Interval'])

        species_df['Species'] = species_df['Interval'].map(four_five_dict)
        species_df['Octave'] = species_df['Species'].map(octave_dict)
        return species_df.reset_index(drop=True)


    def highLine(self):
        '''
        Return a series that corresponds to the highest sounding note of the piece at
        any given moment. Attack information cannot be reliably preserved so
        consecutive repeated notes and rests are combined. If all parts have a rest,
        then "Rest" is shown for that stretch of the piece.'''
        if 'HighLine' not in self.analyses:
            # use m21 objects so that you can do comparison with min
            notes = self._getM21ObjsNoTies()
            # you can't compare notes and rests, so replace rests with a really high note
            lowNote = note.Note('C', octave=-9)
            notes = notes.map(lambda n: lowNote if n.isRest else n, na_action='ignore')
            notes.ffill(inplace=True)
            highLine = notes.apply(max, axis=1)
            highLine = highLine.apply(lambda n: n.nameWithOctave)
            highLine.replace('C-9', 'Rest', inplace=True)
            highLine.name = 'High Line'
            self.analyses['HighLine'] = highLine[highLine != highLine.shift()]
        return self.analyses['HighLine']

    def _emaRowHelper(self, row):
        measures = list(range(row.iat[0], row.iat[2] + 1))
        mCount = row.iat[2] - row.iat[0] + 1
        parts = row.iloc[4:].dropna().index
        part_strings = '+'.join({part for combo in parts for part in combo.split('_')})
        num_parts = part_strings.count('+') + 1

        beats = []
        for meas in measures:
            if meas == row.iat[0] and meas == row.iat[2]:
                beats.append('+'.join(['@{}-{}'.format(row.iat[1], row.iat[3])]*num_parts))
            elif meas == row.iat[0]:  # meas < row.iat[2]
                beats.append('+'.join(['@{}-end'.format(row.iat[1])]*num_parts))
            elif meas > row.iat[0] and meas < row.iat[2]:
                beats.append('+'.join(['@all']*num_parts))
            else: # meas > row.iat[0] and meas == row.iat[2]
                beats.append('+'.join(['@start-{}'.format(row.iat[3])]*num_parts))

        post = ['{}-{}'.format(row.iat[0], row.iat[2]), # measures
            ','.join([part_strings]*mCount),    # parts
            ','.join(beats)]                    # beats
        return '/'.join(post)

    def combineEmaAddresses(self, emas):
        '''
        EMA stands for Enhancing Music Addressability specification, a system we use with the OMAS API
        to cite and render any combination of musical events at a given set of Beats, Measures and Staves.
        Given a list of EMA addresses, `emas`, return a single ema address that combines them into one.  
        Learn more about EMA and OMAS at https://music-encoding.org/projects/ema.html.
        '''
        if isinstance(emas, str):
            return emas
        if len(emas) == 1:
            return emas[0]
        chunks = []
        num_parts = len(self._getPartNames())
        last_m = self.measures().iat[-1, 0]
        for ema in emas:
            ema = ema.replace('start', '1')
            _measures, _parts, _beats = ema.split('/')
            _beats = _beats.replace('1.0-', '1-')
            _beats = _beats.replace('1.0@', '1@')
            measures, parts, beats = _measures.split(','), _parts.split(','), _beats.split(',') 
            for i, meas in enumerate(measures):
                # handle measures
                if meas == 'all':
                    meas == '1-{}'.format(last_m)  # measures 1 through the final measure
                meas = meas.replace('end', str(last_m))
                if '-' in meas:   # this is a measure range, e.g. 9-12
                    start, end = meas.split('-')
                    ms = [str(m) for m in range(int(start), int(end) + 1)]
                    meas = ms[0]
                    measures[i+1:i+1] = ms[1:]
                # handle beats
                if beats[i] == '@all' or beats[i] == '@1-end':
                    bs = '@all'
                else:
                    bs = beats[i].split('+')
                # handle parts
                if parts[i] == 'all':
                    ps = [str(x) for x in range(1, num_parts + 1)]
                else:
                    ps = parts[i].replace('end', str(num_parts))
                    ps = ps.split('+')
                    for _j, _p in enumerate(ps):
                        if '-' in _p:
                            start, end = _p.split('-')
                            if end == 'end':
                                end = num_parts
                            parts_in_range = [str(part) for part in range(int(start), int(end) + 1)]
                            for part in parts_in_range:
                                if isinstance(bs, str):
                                    chunks.append((meas, part, bs))
                                else:
                                    chunks.append((meas, part, bs[_j]))
                        if isinstance(bs, str):
                            chunks.append((meas, _p, bs))
                        else:
                            chunks.append((meas, _p, bs[_j]))
                                    
        # collect the beats for the addresses at the same measure and part
        mp2bs = {}
        for chunk in chunks:
            key = (chunk[0], chunk[1])
            if key not in mp2bs:
                mp2bs[key] = [chunk[2]]
            else:
                mp2bs[key].append(chunk[2])

        # combine the beats into one for each measure-part combo
        slices = [(*mp, '@all') if '@all' in bs else (*mp, ''.join(set(bs))) for mp, bs in mp2bs.items()]
        # sort by part number, then by measure so the slices are ordered by measure then part number
        df = pd.DataFrame(slices, columns=['Measure', 'Part', 'Beat']).sort_values(['Measure', 'Part'])
        mpost = df.Measure.unique()
        ppost = ','.join(['+'.join(df.loc[df.Measure == _m, 'Part']) for _m in mpost])
        bpost = ','.join(['+'.join(df.loc[df.Measure == _m, 'Beat']) for _m in mpost])
        mpost = ','.join(mpost)
        return '/'.join((mpost, ppost, bpost))

    def _hr_helper(self, row, ngrams):
        this_hr = row["Offset"]
        ret = ngrams.loc[[this_hr]]
        full_ema = self.emaAddresses(df=ret, mode='')
        full_ema = full_ema.reset_index()
        ema = full_ema['EMA']
        return ema


    def _ptype_ema_helper(self, row, mel, ngrams, ngram_length):
        # Initialize dict and df
        dictionary = {}
        
        # Get row values for offsets and voices for the given row from p_types
        offsets = row['Offsets']
        voices = row['Voices']
        
        # Make dict
        for f, s in zip(offsets, voices):
            if f not in dictionary:
                dictionary[f] = []
            dictionary[f].append(s)
        
        # Slice of ngrams corresponding to this point - CREATE DEEP COPY
        short_ngrams = ngrams.loc[offsets]
        # use dict values to build offset and column sets
        for offset, voice_list in dictionary.items():
            columns_to_replace = short_ngrams.columns.difference(voice_list)
            # Replace the values with NaN
            # updated 4/24 to remove repeating voice error
            short_ngrams.loc[offset, columns_to_replace] = np.nan
            short_ngrams.dropna(how='all', inplace=True)
        # Now deal with the durations
        durations = self.durations(df=mel, n=ngram_length, mask_df=short_ngrams)
        
        #  Mask durations with ngrams
        masked_durations = durations.where(short_ngrams.notna())

        # Create the new MultiIndex directly from the original DataFrame structure
        first_level = []  # Original row indices
        second_level = []  # Original row index + duration value

        for row_idx in short_ngrams.index:
            # For each row, find the corresponding duration value
            # Get the first non-NaN duration value from the masked durations for this row
            row_durations = masked_durations.loc[row_idx]
            non_nan_durations = row_durations.dropna()
            
            if len(non_nan_durations) > 0:
                # Use the first non-NaN duration value
                duration_val = non_nan_durations.iloc[0]
                second_idx = row_idx + duration_val
            else:
                # No valid duration, use original index
                second_idx = row_idx
            
            first_level.append(row_idx)
            second_level.append(second_idx)

        # Create MultiIndex and new DataFrame
        multi_idx = pd.MultiIndex.from_arrays([first_level, second_level], names=["First", "Last"])

        # Create the final DataFrame with MultiIndex
        short_ngrams_with_full_durs = short_ngrams.copy()
        short_ngrams_with_full_durs.index = multi_idx

        # ngrams = short_ngrams_with_full_durs
        emas = self.emaAddresses(df=short_ngrams_with_full_durs, mode='mel')
        complete_ema = self.combineEmaAddresses(emas)
        
        return complete_ema

    # 
    # test
    def emaAddresses(self, df=None, mode='', combine_unisons=None):
        '''
        Return a df that is the same shape as the passed df. Currently only works for 1D ngrams,
        like melodic ngrams. The `mode` parameter is detected automatically if it isn't passed.

        The `mode` parameter can be set to 'melodic', 'cadences', 'cvfs', or 'homorhythm' to specify the type of EMA addresses to return. If `mode` is not specified, it will be inferred based on the structure of the input dataframe.

        Example usage:
        --------
        ```python
        mel = piece.melodic()
        ng = piece.ngrams(df=mel, n=4, offsets='both')
        ema = piece.emaAddresses(df=ng, mode='melodic')
        ```
        '''
        if isinstance(df, pd.DataFrame):
            ret = df.copy()
        if mode == 'melodic':
            newCols = []
            for i in range(len(ret.columns)):
                part = ret.iloc[:, i].dropna()
                notes = self.notes().loc[:, part.name].dropna()
                new_index = []
                for (_first, _last) in part.index:
                    new_index.append((notes.loc[:_first].index[-2], _last))
                part.index = pd.MultiIndex.from_tuples(new_index, names=part.index.names)
                newCols.append(part)
            ret = pd.concat(newCols, axis=1, sort=True)
        elif mode.startswith('c'):  # cadences/cvfs mode
            ret = self.cvfs(keep_keys=True, offsets='both').copy()
            ngrams = ret.iloc[:, len(self._getPartNames()):]
            addresses = self.emaAddresses(df=ngrams, mode='')
            if isinstance(df, pd.DataFrame) and ('First' in df.index.names and 'Last' in df.index.names):
                return addresses
            else:
                uni = addresses.index.levels[-1].unique()
                ret = pd.Series(index=uni, name='EMA').astype(str)
                for un in uni:
                    val = self.combineEmaAddresses(addresses.loc[(slice(None), un)].to_list())
                    ret.at[un] = val
                return ret
        # hr mode--works with HR dataframe, adding ema address to each hr passage (= row).  
        # pass in output of hr = piece.homorhythm() as the df and set mode = 'hr'
        elif mode == 'homorhythm': # hr mode
            if isinstance(df, pd.DataFrame):
                hr = df.copy()
                ngram_length = int(hr.iloc[0]['ngram_length'])
                nr = self.notes()
                dur = self.durations(df = nr)
                ngrams = self.ngrams(df = dur, n = ngram_length, offsets = 'both', exclude=[])
                hr = hr.reset_index()
                hr['ema'] = hr.apply(lambda row: self._hr_helper(row, ngrams), axis=1)
                hr.set_index(['Measure', 'Beat', 'Offset'], inplace=True)
                return hr  
        # for ptypes output
        # pass in output of p_types = piece.presentationTypes() as the df and set mode = 'p_types'
        elif mode == 'p_types': # p_type mode
            if isinstance(df, pd.DataFrame):
                # print(df.columns)
                # p_types = df.copy()
                # ngram_length = 4
                ngram_length = len(df.iloc[0]['Soggetti'][0])
                nr = self.notes(combineUnisons = combine_unisons)
                mel = self.melodic(df = nr, end=False)
                ngrams = self.ngrams(df=mel, n=ngram_length)
                
                # now get the ema addresses for each row of p_types
                # note that we need to pass the mel, ngrams, durs and ngram length to the helper function
                # so that it can calculate the ema addresses for each row
                df['ema'] = df.apply(lambda row: self._ptype_ema_helper(row, mel, ngrams, ngram_length), axis=1)
                return df
        
        if isinstance(df, pd.DataFrame):
            if len(df) >= 1:
                idf = ret.index.to_frame()
                _measures = self.measures().iloc[:, 0]
                measures = idf.map(lambda i: _measures.loc[:i].iat[-1])
                _beats = self.beatIndex()
                beats = idf.map(lambda i: _beats[i])
                res = pd.concat([measures['First'], beats['First'], measures['Last'], beats['Last']], axis=1, sort=True)
                res.columns = ['First Measure', 'First Beat', 'Last Measure', 'Last Beat']
                ret = self.numberParts(ret)
                res = pd.concat([res, ret], axis=1, sort=True)
                res = res.apply(self._emaRowHelper, axis=1)
                res.name = 'EMA'
                return res

    def linkExamples(self, df, piece_url='', mode='', combine_unisons=None):
        '''
        Given a dataframe of EMA addresses, return a dataframe of clickable
        links to the EMA React app. The `piece_url` parameter is the URL of the
        piece on the EMA React app. If you don't pass a `piece_url`, the method
        will try to construct one based on the piece's metadata. The resulting
        dataframe will have the same data results, but instead of plain text
        they will be links to highlighted examples of each result.

        Learn more about the EMA React Application at https://github.com/RichardFreedman/ema_react_app.

        The `mode` parameter can be set to 'melodic', 'cadences', 'p_types', or 'homorhythm' to specify the type of EMA addresses to return. If `mode` is not specified, it will be inferred based on the structure of the input dataframe.
        '''
        if piece_url == '':
            if self.path.startswith('https://'):
                piece_url = self.path
            else:
                print('No piece URL was passed and the piece was not downloaded from a public respository. Please provide a piece_url.')
                return

        # Initialize variables
        data_col_name = None
        ema = None
        
        # Detect mode if not passed, or validate if passed
        if mode != '':
            mode = mode.lower()
        else:   # detect mode if it is not passed
            if 'hr_voices' in df.columns:
                mode = 'homorhythm'
            elif 'Presentation_Type' in df.columns:
                mode = 'p_types'
            elif 'CVFs' in df.columns:
                mode = 'cadences'
            elif all(self._getPartNames() == df.columns):
                if any(char in df.values for char in 'CAyca'):
                    print('Running on cadences which have the same ema addresses as cvfs...')
                    return self.linkExamples(self.cadences(), piece_url)
                else:
                    mode = 'melodic'
            else:
                raise ValueError(f"Cannot detect mode from DataFrame columns: {df.columns.tolist()}")

        # Set data column name and generate EMA addresses based on mode
        if mode == 'p_types':
            data_col_name = 'Presentation_Type'
            ema = pd.DataFrame(self.emaAddresses(df, mode=mode, combine_unisons=combine_unisons)['ema'])

        elif mode == 'homorhythm':
            data_col_name = 'hr_voices'
            ema = pd.DataFrame(self.emaAddresses(df, mode=mode)['ema'])
        elif mode == 'cadences':
            data_col_name = 'CadType'
            ema = pd.DataFrame(self.emaAddresses(df, mode=mode))
        elif mode == 'melodic':
            # Melodic mode is handled separately below - no need to initialize ema
            pass
        else:
            # Handle unknown modes
            raise ValueError(f"Unsupported mode: {mode}")

        # Format string for creating HTML links
        fmt = '<a href="{}&{}" rel="noopener noreferrer" target="_blank">{}</a>'
        
        if mode == 'melodic':
            res = []
            # this loop is needed because the "last" offset of df is the beginning
            # of its last event, whereas in temp it's the beginning of the next event
            for col in range(len(df.columns)):
                col_urls = pd.DataFrame(self.emaAddresses(df.take([col], axis=1), mode=mode).dropna())
                col_urls = col_urls.map(ImportedPiece._constructColumnwiseUrl, na_action='ignore', piece_url=piece_url)
                col_data = df.iloc[:, col].dropna()
                links = [] if col_data.empty else [fmt.format(url,
                    urllib.parse.urlencode({'observation': f' {col_data.iat[ii]}'}),
                    col_data.iat[ii])
                    for ii, url in enumerate(col_urls['EMA'])]
                col_links = pd.Series(links, name=col_data.name, index=col_data.index)   # use df's index vals
                res.append(col_links)
            res = pd.concat(res, axis=1, sort=True)
        else:
            col_urls = ema.map(lambda cell: ImportedPiece._constructColumnwiseUrl(cell, piece_url), na_action='ignore')
            col_data = df.loc[:, data_col_name]
            links = [fmt.format(col_urls.iat[col_urls.index.get_loc(ndx), 0],
                urllib.parse.urlencode({'observation': f' {col_data.at[ndx]}'}),
                col_data.at[ndx])
                if isinstance(col_data.at[ndx], (str, list)) else np.nan for ndx in col_data.index]
            res = df.copy()
            res[data_col_name] = links
            if 'ema' in res.columns:
                res.drop(columns='ema', inplace=True)
        
        display(HTML(res.to_html(render_links=True, escape=False)))

    def _constructColumnwiseUrl(cell, piece_url):
        ema_expression = ''.join(("/", cell, "/highlight"))
        ema_measures = re.findall(r'\d+', cell.split("/", 1)[0])
        ema_measure_integers = [int(x) for x in ema_measures]
        min_meas = min(ema_measure_integers)
        max_meas = max(ema_measure_integers)
        mr = f"{min_meas}-{max_meas}"
        # not needed as of 4/24
        # measure_range = {"measureRange": mr}
        # json_string = json.dumps(measure_range)
        # encoded_mr = urllib.parse.quote(json_string)
        params = {
            "pieceURL": piece_url,
            "ema_expression": ema_expression,
            "measure_range": mr
        }
        query_string = urllib.parse.urlencode(params)
        react_app_url = "https://RichardFreedman.github.io/ema_react_app/"
        url = ''.join((react_app_url, '?', query_string))
        return url

    def _getBeatUnit(self):
        '''
        Return a dataframe of the duration of the beat for each time signature
        object in the piece. The duration is expressed as a float where 1.0 is
        a quarter note, 0.5 is an eighth note, etc. This is useful for
        calculating the beat strength of notes and rests.
        '''
        tsigs = self._getM21TSigObjs()
        tsigs.columns = self._getPartNames()
        df = tsigs.map(lambda tsig: tsig.beatDuration.quarterLength, na_action='ignore')
        return df

    def beats(self):
        '''
        Return a table of the beat positions of all the notes and rests.

        Beats are expressed as floats. The downbeat of each measure is 1.0, and
        all other metric positions in a measure are given smaller numbers
        approaching zero as their metric weight decreases. Results from this
        method should not be sent to the regularize method.

        The weights are determined by music21's `beatStrength` method, which is based on the prevailing time signature at each moment in the piece.    
        '''
        if 'Beats' not in self.analyses:
            nr = self.notes()
            nrOffs = nr.apply(lambda row: row.index)
            ms = self.measures().apply(lambda row: row.index)
            temp = pd.concat([ms, nr], axis=1, sort=True)
            ms = temp.iloc[:, :len(ms.columns)].ffill()
            ms = ms[nr.notnull()]
            offFromMeas = nrOffs - ms
            beatDur = self._getBeatUnit()
            temp = pd.concat([beatDur, nr], axis=1, sort=True)
            beatDur = temp.iloc[:, :len(beatDur.columns)].ffill()
            beatDur = beatDur[nr.notnull()]
            self.analyses['Beats'] = (offFromMeas / beatDur) + 1
        return self.analyses['Beats']

    def beatIndex(self):
        '''
        Return a series of the first valid value in each row of .beats().

        This is useful for getting the beat position of a given timepoint (i.e.
        index value) in the piece. You would use this method to lookup the beat
        position of a given offset (timepoint) in a piece. Provided there is a
        note or rest in any voice at that offset, the `beatIndex` results will
        have a value at that index.

        Results from this method should not be sent to
        the `regularize` method. 
        '''
        if 'BeatIndex' not in self.analyses:
            ser = self.beats().dropna(how='all').apply(lambda row: row.dropna().iat[0], axis=1)
            self.analyses['BeatIndex'] = ser
        return self.analyses['BeatIndex']

    @_records_settings()
    def detailIndex(self, df, measure=True, beat=True, offset=False, t_sig=False,
        key_sig=False, sounding=False, progress=False, lowest=False, highest=False, _all=False):
        '''
        Return the passed dataframe with a multi-index of any combination of the
        measure, beat, offset, prevailing time signature, and progress towards
        the end of the piece (0-1) in the index labels. At least one must be
        chosen, and the default is to have measure and beat information, but no
        other information. Here are all the Boolean parameters that default to `False`,
        but that you can set to `True` if you also want to see them:

        * offset: row's offset (distance in quarter notes from beginning, 1.0 = one quarter note)
        * t_sig: the prevailing time signature
        * key_sig: the prevailing system key signature, as music21's .sharps value
          (positive = number of sharps, negative = number of flats, 0 = none)
        * sounding: how many voices are sounding (i.e. not resting) at this point
        * progress: 0-1 how far along in the piece this moment is, 0 = beginning, 1 = last attack onset
        * lowest: the lowest sounding note at this moment
        * highest: the highest sounding note at this moment

        You can also pass `_all=True` to include all these types of index information.
        '''
        cols = [df]
        names = []
        if _all:
            measure, beat, offset, t_sig, key_sig, sounding, progress, lowest, highest = [True] * 9
        if measure:
            cols.append(self.measures().iloc[:, 0])
            names.append('Measure')
        if beat:
            cols.append(self.beatIndex())
            names.append('Beat')
        if offset:
            cols.append(df.index.to_series())
            names.append('Offset')
        if t_sig:
            cols.append(self.timeSignatures().iloc[:, 0])
            names.append('TSig')
        if key_sig:
            cols.append(self.keySignatures().iloc[:, 0])
            names.append('KeySig')
        if sounding:
            cols.append(self.soundingCount())
            names.append('Sounding')
        if progress:
            prog = (df.index / self.notes().index[-1]).to_series()
            prog.index = df.index
            cols.append(prog)
            names.append('Progress')
        if lowest:
            cols.append(self.lowLine())
            names.append('Lowest')
        if highest:
            cols.append(self.highLine())
            names.append('Highest')
        temp = pd.concat(cols, axis=1, sort=True)
        temp2 = temp.iloc[:, len(df.columns):].ffill()
        if measure:
            temp2.iloc[:, 0] = temp2.iloc[:, 0].astype(int)
        mi = pd.MultiIndex.from_frame(temp2, names=names)
        ret = temp.iloc[:, :len(df.columns)].copy()
        ret.index = mi
        ret.dropna(inplace=True, how='all')
        ret.sort_index(inplace=True)
        return ret

    def di(self, df, measure=True, beat=True, offset=False, t_sig=False, key_sig=False,
        sounding=False, progress=False, lowest=False, highest=False, _all=False):
        """
        Convenience shortcut for .detailIndex. See that method's documentation for instructions.
        """
        return self.detailIndex(df=df, measure=measure, beat=beat, offset=offset, t_sig=t_sig,
            key_sig=key_sig, sounding=sounding, progress=progress, lowest=lowest, highest=highest, _all=_all)

    def _beatStrengthHelper(self, noteOrRest):
        '''
        Return the beat strength of a note or rest.

        This follows the music21 conventions where the downbeat is equal to 1, and
        all other metric positions in a measure are given smaller numbers approaching
        zero as their metric weight decreases.
        '''
        if hasattr(noteOrRest, 'beatStrength'):
            return noteOrRest.beatStrength
        return noteOrRest

    def beatStrengths(self):
        '''
        Returns a table of the beat strengths of all the notes and rests in
        the piece. This follows the music21 conventions where the downbeat is
        equal to 1, and all other metric positions in a measure are given
        smaller numbers approaching zero as their metric weight decreases.
        
        Results from this method should not be sent to the `regularize` method.
        '''
        if 'BeatStrength' not in self.analyses:
            df = self._getM21ObjsNoTies().map(self._beatStrengthHelper)
            self.analyses['BeatStrength'] = df
        return self.analyses['BeatStrength']

    def _getM21TSigObjs(self):
        '''
        Return a dataframe of the time signature objects in the piece.

        This is useful for getting the prevailing time signature at any given
        moment in the piece.
        '''
        if 'M21TSigObjs' not in self.analyses:
            tsigs = []
            for part in self._getFlatParts():
                tsigs.append(pd.Series({ts.offset: ts for ts in part.getTimeSignatures()}))
            df = pd.concat(tsigs, axis=1, sort=True)
            self.analyses['M21TSigObjs'] = df
        return self.analyses['M21TSigObjs']

    def timeSignatures(self):
        """
        Return a data frame containing the time signatures and their offsets.

        This is useful for getting the prevailing time signature at any given
        moment in the piece. The time signature is expressed as a string taken
        from music21's `.ratioString` attribute. For example, 4/4 time is
        expressed as "4/4", 3/4 time is expressed as "3/4", etc.
        """
        if 'TimeSignature' not in self.analyses:
            df = self._getM21TSigObjs()
            df = df.map(lambda ts: ts.ratioString, na_action='ignore')
            df.columns = self._getPartNames()
            self.analyses['TimeSignature'] = df
        return self.analyses['TimeSignature']

    def _getM21KeySigObjs(self):
        '''
        Return a dataframe of the key signature objects in the piece.

        This is useful for getting the prevailing (systemic) key signature at
        any given moment in the piece.
        '''
        if 'M21KeySigObjs' not in self.analyses:
            ksigs = []
            for part in self._getFlatParts():
                ksigs.append(pd.Series({ks.offset: ks for ks in part.getElementsByClass(['KeySignature'])}))
            df = pd.concat(ksigs, axis=1, sort=True)
            self.analyses['M21KeySigObjs'] = df
        return self.analyses['M21KeySigObjs']

    def keySignatures(self):
        """
        Return a data frame containing the key signatures and their offsets.

        This is useful for getting the prevailing system key signature (i.e.
        the sharps/flats printed at the start of each staff) at any given
        moment in the piece. Following music21's `.sharps` convention, the value
        is a positive integer for the number of sharps, a negative integer for
        the number of flats, and 0 for no accidentals in the key signature.
        """
        if 'KeySignature' not in self.analyses:
            df = self._getM21KeySigObjs()
            df = df.map(lambda ks: ks.sharps, na_action='ignore')
            df.columns = self._getPartNames()
            self.analyses['KeySignature'] = df
        return self.analyses['KeySignature']

    def measures(self):
        """
        This method retrieves the offsets of each measure in each voice.

        Measures are expressed as integers.
        """
        if "Measure" not in self.analyses:
            parts = self._getFlatParts()
            partMeasures = []
            for part in parts:
                partMeasures.append(pd.Series({m.offset: m.measureNumber \
                    for m in part.makeMeasures().getElementsByClass(['Measure'])}))
            df = pd.concat(partMeasures, axis=1, sort=True)
            df.columns = self._getPartNames()
            self.analyses["Measure"] = df
        return self.analyses["Measure"]

    def barlines(self):
        """
        This method retrieves some of the barlines. It's not clear how music21
        picks them, but this seems to get all the double barlines which helps
        detect section divisions.
        """
        if "Barline" not in self.analyses:
            parts = self._getFlatParts()
            partBarlines = []
            for part in parts:
                partBarlines.append(pd.Series({b.offset: b.type \
                    for b in part.getElementsByClass(['Barline'])}))
            df = pd.concat(partBarlines, axis=1, sort=True)
            df.columns = self._getPartNames()
            self.analyses["Barline"] = df
        return self.analyses["Barline"]

    def soundingCount(self):
        """
        Return a series with the number of parts that currently sounding.

        This information is included the .cadences method so you can filter cadence
        results based on how many voices are sounding at the time of the cadence.
        It is also available in the `.detailIndex` method to add this information to
        almost any dataframe CRIM-Intervals provides.
        """
        if not 'SoundingCount' in self.analyses:
            nr = self.notes().ffill()
            df = nr[nr != 'Rest']
            ser = df.count(axis=1)
            ser.name = 'Sounding'
            self.analyses['SoundingCount'] = ser
        return self.analyses['SoundingCount']

    def _zeroIndexIntervals(ntrvl):
        '''
        Change diatonic intervals so that they count the number of steps, i.e.
        unison = 0, second = 1, etc.
        '''
        if ntrvl == 'Rest':
            return ntrvl
        val = int(ntrvl)
        if val > 0:
            return str(val - 1)
        return str(val + 1)

    def _harmonicIntervalHelper(row):
        if hasattr(row.iat[1], 'isRest') and hasattr(row.iat[0], 'isRest'):
            if row.iat[1].isRest or row.iat[0].isRest:
                return 'Rest'
            elif row.iat[1].isNote and row.iat[0].isNote:
                return interval.Interval(row.iat[0], row.iat[1])
        return np.nan

    def _melodicIntervalHelper(row):
        if hasattr(row.iat[0], 'isRest'):
            if row.iat[0].isRest:
                return 'Rest'
            elif row.iat[0].isNote and hasattr(row.iat[1], 'isNote') and row.iat[1].isNote:
                return interval.Interval(row.iat[1], row.iat[0])
        return np.nan

    def _melodifyPart(ser, end):
        '''
        Convert a series of music21 notes or rests to melodic intervals.

        If end is `True`, the intervals will be from the end of the note to the start
        of the next note. If end is `False`, the intervals will be from the start of
        the note to the start of the next note.
        '''
        ser.dropna(inplace=True)
        shifted = ser.shift(1) if end else ser.shift(-1)
        partDF = pd.concat([ser, shifted], axis=1, sort=True)
        if end:
            res = partDF.apply(ImportedPiece._melodicIntervalHelper, axis=1).dropna()
        else:  # not a typo, this uses _harmonicIntervalHelper if end == False
            res = partDF.apply(ImportedPiece._harmonicIntervalHelper, axis=1).dropna()
        return res

    def _strToM21Obj(cell):
        '''
        Convert a df cell from a string to a music21 note or rest. NAs are ignored.'''
        if cell == 'Rest':
            return note.Rest()
        return note.Note(cell)

    def _getM21MelodicIntervals(self, end, df):
        key = 'M21MelodicIntervals' + 'End' if end else 'Start'
        if key not in self.analyses or df is not None:
            if df is None:
                m21Objs = self._getM21ObjsNoTies()
            else:
                m21Objs = df.map(ImportedPiece._strToM21Obj, na_action='ignore')
            _df = m21Objs.apply(ImportedPiece._melodifyPart, args=(end,))
            if df is not None:
                return _df
            self.analyses[key] = _df
        return self.analyses[key]

    def _getRegularM21MelodicIntervals(self, unit):
        m21Objs = self._getM21ObjsNoTies()
        m21Objs = self.regularize(m21Objs, unit=unit)
        return m21Objs.apply(ImportedPiece._melodifyPart, args=(True,))

    def _qualityDirectedCompound(cell):
        if hasattr(cell, 'direction'):
            if cell.direction.value >= 0:
                return cell.name
            else:
                return '-' + cell.name
        return cell

    def _qualityDirectedSimple(cell):
        if hasattr(cell, 'semiSimpleName'):
            if cell.direction.value > 0:
                return cell.semiSimpleName
            else:
                return '-' + cell.semiSimpleName
        return cell

    def _noQualityDirectedSimple(cell):
        if hasattr(cell, 'simpleName'):
            if cell.direction.value == -1:
                return '-' + cell.simpleName[1:]
            else:
                return cell.simpleName[1:]
        else:
            return cell

    def _noQualityDirectedSemiSimple(cell):
        if hasattr(cell, 'semiSimpleName'):
            if cell.direction.value == -1:
                return '-' + cell.semiSimpleName[1:]
            else:
                return cell.semiSimpleName[1:]
        else:
            return cell

    def _durationalRatioHelper(self, row, end):
        _row = row.dropna()
        res = _row / _row.shift(1)
        if not end:
            res = res.shift(-1)
        return res

    def durationalRatios(self, df=None, end=True):
        '''
        Return durational ratios of each item in each column compared to the
        previous item in the same column. If a df is passed, it should be of
        float or integer values. If no df is passed, the default results from
        `.durations` will be used as input (durations of notes and rests).

        The `end` parameter works the same as for `.melodic()`. It associates the
        durational ratios with the start of the first event rather than with the
        start of the second event.
        '''
        cachable = False
        key = ('DurationalRatios', end)
        if df is None:
            cachable = True
            if key in self.analyses:
                return self.analyses['DurationalRatios']
            df = self.durations()
        res = df.apply(self._durationalRatioHelper, args=(end,)).dropna(how='all')
        if cachable:
            self.analyses['DurationalRatios'] = res
        return res

    def distance(self, df=None, n=3):
        '''
        Return the distances between all the values in df which should be a
        dataframe of strings of integer ngrams. Specifically, this is meant for
        0-indexed, directed, and compound melodic ngrams. If nothing is passed
        for df, melodic ngrams of this type will be provided at the value of n
        passed. An alternative that would make sense would be to use chromatic
        melodic intervals instead.

        Parameters
        ----------
        df : pandas.DataFrame, optional
            A dataframe of strings of integer ngrams. If not passed, melodic
            ngrams of this type will be calculated at the value of `n`.
        n : int, optional (default 3)
            The ngram length to use when `df` is not passed. Ignored if `df`
            is passed.

        Returns
        -------
        pandas.DataFrame
            A square distance matrix indexed and columned by the unique ngram
            values found in `df`.

        Examples
        --------
        Call like this:

        ```python
        importedPiece.distance()
        ```

        If you don't pass a value for df, you can specify a different value
        for n to change from the default of 3:

        ```python
        importedPiece.distance(n=5)
        ```

        If you already have the melodic ngrams calculated for a different
        aspect of your query, you can pass that as df to save a little
        runtime on a large query. Note that if you pass something for df,
        the n parameter will be ignored:

        ```python
        mel = importedPiece.melodic('z', True, True)
        ngrams = importedPiece.ngrams(df=mel, n=4, exclude=['Rest'])
        importedPiece.distance(df=ngrams)
        ```

        To search the table for the distances from a given pattern, just get
        the column of that name. This example looks for distances involving a
        melodic pattern that goes up a step, down a third, up a step, down a
        third:

        ```python
        dist = importedPiece.distance(n=4)
        target = '1, -2, 1, -2'
        col = dist[target]
        ```

        If you then want to filter that column, say to distances less than or
        equal to 2, do this:

        ```python
        col[col <= 2]
        ```
        '''
        if df is None:
            df = self.melodic('z', True, True)
            df = self.ngrams(df=df, n=n, exclude=['Rest'])
        uni = df.stack().unique()
        ser = pd.Series(uni)
        df = pd.DataFrame.from_records(ser.apply(lambda cell: tuple(tuple_to_list(cell, cast=int))))
        cols = [(df - df.loc[i]).abs().apply(sum, axis=1) for i in df.index]
        dist = pd.concat(cols, axis=1, sort=True)
        dist.columns = uni
        dist.index = uni
        return dist

    # July 2022 helper for flexed entries
    def _flexed_sum(self, item, head_flex):
        if item[0] <= head_flex:
            item[0] = 0
        return sum(item)

    # July 2022 helper for flexed entries updated
    def flexed_distance(self, head_flex, df=None, n=3):
          '''
          Return the distances between all the values in df which should be a
          dataframe of strings of integer ngrams. Specifically, this is meant for
          0-indexed, directed, and compound melodic ngrams. If nothing is passed
          for df, melodic ngrams of this type will be provided at the value of n
          passed. An alternative that would make sense would be to use chromatic
          melodic intervals instead.

          This function differs from "distance" in that it treats the first item in
          each ngram differently from the others. That is, the first item can "flex"
          differently from the remainder. Thus users can choose an overall body_flex
          of "0" while still allowing flexing only at the head of the ngram.

          The default flex is up to "1" unit of difference, but passing the "head_flex"
          argument allows users to set their own threshold.

          This function is meant mainly for melodic ngrams, but it can also be used
          for durational ngrams.

          Parameters
          ----------
          head_flex : int
              The threshold of difference allowed for the first item in each
              ngram.
          df : pandas.DataFrame, optional
              A dataframe of strings of integer ngrams. If not passed, melodic
              ngrams of this type will be calculated at the value of `n`.
          n : int, optional (default 3)
              The ngram length to use when `df` is not passed. Ignored if `df`
              is passed.

          Returns
          -------
          pandas.DataFrame
              A square distance matrix indexed and columned by the unique ngram
              values found in `df`, using the flexed head comparison.

          Examples
          --------
          Call like this:

          ```python
          importedPiece.flexed_distance()
          ```

          If you don't pass a value for df, you can specify a different value
          for n to change from the default of 3:

          ```python
          importedPiece.flexed_distance(n=5)
          ```

          If you already have the melodic ngrams calculated for a different
          aspect of your query, you can pass that as df to save a little
          runtime on a large query. Note that if you pass something for df,
          the n parameter will be ignored:

          ```python
          mel = importedPiece.melodic('z', True, True)
          ngrams = importedPiece.ngrams(df=mel, n=4, exclude=['Rest'])
          importedPiece.flexed_distance(df=ngrams)
          ```

          To search the table for the distances from a given pattern, just get
          the column of that name. This example looks for distances involving a
          melodic pattern that goes up a step, down a third, up a step, down a
          third:

          ```python
          dist = importedPiece.flexed_distance(n=4)
          target = '1, -2, 1, -2'
          col = dist[target]
          ```

          If you then want to filter that column, say to flexed distances less
          than or equal to 2, do this:

          ```python
          col[col <= 2]
          ```
          '''
          if df is None:
              df = self.melodic('z', True, True)
              df = self.ngrams(df=df, n=n, exclude=['Rest'])
          uni = df.stack().unique()
          ser = pd.Series(uni)
          df = pd.DataFrame.from_records(ser.apply(lambda cell: tuple(tuple_to_list(cell, cast=int))))
          cols = [(df - df.loc[i]).abs().apply(self._flexed_sum, axis=1, args=(head_flex,)) for i in df.index]
          dist = pd.concat(cols, axis=1, sort=True)
          dist.columns = uni
          dist.index = uni
          return dist

    @_records_settings('melodic', ('kind', 'directed', 'compound', 'unit', 'end'))
    def melodic(self, kind='q', directed=True, compound=True, unit=0, end=True, df=None):
        '''
        Return melodic intervals for all voice pairs. Each melodic interval
        is associated with the starting offset of the second note in the
        interval.

        * To associate intervals with the offset of the first notes,
        pass `end=False`.

        * If you want melodic intervals measured at a regular
        duration, do NOT pipe this method's result to the `regularize` method.
        Instead, pass the desired regular durational interval as an integer or
        float as the `unit` parameter.

        For example, to get melodic intervals measured at every quarter note:

        ```python
        mel_at_quarter = importedPiece.melodic(unit=1.0)
        ```

        Parameters
        ----------
        kind : str, optional (default 'q')
            Use "q" (default) for diatonic intervals with quality, "d" for
            diatonic intervals without quality, "z" for zero-indexed diatonic
            intervals without quality (i.e. unison = 0, second = 1, etc.), or
            "c" for chromatic intervals. Only the first character is used,
            and it's case insensitive.
        directed : bool, optional (default True)
            Defaults to True which shows that the voice that is lower on the
            staff is a higher pitch than the voice that is higher on the
            staff. This is designated with a "-" prefix.
        compound : bool, optional (default True)
            Whether to use compound (True, default) or simple (False)
            intervals. In the case of simple diatonic intervals, it
            simplifies to within the octave, so octaves don't get simplified
            to unisons. But for semitonal intervals, an interval of an octave
            (12 semitones) does get simplified to a unison (0).
        unit : int or float, optional (default 0)
            Regular durational interval at which to measure melodic
            intervals. See the documentation of the `regularize` method for
            more about this.
        end : bool, optional (default True)
            True (default) associates each melodic interval with the offset
            of the second note in the interval. Pass False to change this to
            the first note in each interval.
        df : pandas.DataFrame, optional
            None (default) is the standard behavior. Pass a df of note and
            rest strings to calculate the melodic intervals in any dataframe.
            For example, if you want to find the melodic intervals between
            notes, but don't want to count repetitions of the same note as an
            interval, first run .notes(combineUnisons=True) then pass that
            result as the df parameter for .melodic. Results are not cached
            in this case.

        Returns
        -------
        pandas.DataFrame
            Melodic intervals in each part.
        '''
        kind = kind[0].lower()
        kind = {'s': 'c'}.get(kind, kind)
        _kind = {'z': 'd'}.get(kind, kind)
        settings = (_kind, directed, compound)
        key = ('MelodicIntervals', kind, directed, compound, end)
        if key not in self.analyses or unit or df is not None:
            _df = self._getRegularM21MelodicIntervals(unit) if unit else self._getM21MelodicIntervals(end, df)
            _df = _df.map(self._intervalMethods[settings], na_action='ignore')
            if kind == 'z':
                _df = _df.map(ImportedPiece._zeroIndexIntervals, na_action='ignore')
            if unit or df is not None:
                return _df
            else:
                self.analyses[key] = _df
        return self.analyses[key]

    def _patternToSeries(self, pattern):
        output_list = []
        output_list.append(0)
        output_list.append(pattern[0])
        for i in range(1, len(pattern)):
            output_list.append(sum(pattern[0:i]) + pattern[i])
        return output_list

    def _createGraphList(self, pattern_list):
        '''
        helper function for graphing interval families
        '''
        graph_list = []
        for item in pattern_list:
            if not isinstance(item, (tuple, str)):
                print("Intervals are not of type: String or Tuple")
                return None
            temp_item = tuple_to_list(item, cast=int)
            graph_list.append(self._patternToSeries(temp_item))
        return graph_list

    # do we need to set a default length for the following?
    # is the typical use code correct? Do we pass in piece?
    def graphIntervalFamilies(self, length=4, combineUnisons=True, kind="d", end=False, variableLength=False, suggestedPattern=None, useEntries=True, arriveAt=None, includeLegend=False):

        '''
        It is possible to select:

        ```python
        length=4
        combineUnisons=True
        kind="d"
        end=False
        variableLength=False
        suggestedPattern=None
        useEntries=True
        ```

        Examples
        --------
        Graphing the Interval Families with `length=4` and `useEntries=True` by default:

        ```python
        graphIntervalFamilies()
        ```

        Another useful option is `variableLength=True`, therefore including **all unique patterns up to the specified length**:

        ```python
        graphIntervalFamilies(length=4, variableLength=True)
        ```

        We can narrow down patterns of interested by specifying `suggestedPattern=Tuple(Str*)`, for example looking for **all patterns that start with `-2, -2`**:

        ```python
        graphIntervalFamilies(length=4, variableLength=True, suggestedPattern=("4", "2"))
        ```
        '''
        # runs sns plot layout
        self._plot_default()

        local_ngrams = pd.DataFrame(columns=self.notes().columns)

        if length < 1:
            print("Please use length >= 1")
            return None

        if kind not in ["d", "z", "c"]:
            print("\n Warning: you might encounter an error due to using an uncommon interval kind. \n Currently, we have been working with \"z\", \"d\", and \"c\"")

        if variableLength:
            loop_start = 1
        else:
            loop_start = length

        for i in range(loop_start, length + 1):
            loop_notes = self.notes(combineUnisons=True)
            loop_melodic = self.melodic(df=loop_notes, kind=kind, end=end)
            if useEntries:
                loop_ngrams = self.entries(df=loop_melodic, n=int(i), exclude=["Rest"]).fillna('')
            else:
                loop_ngrams = self.ngrams(df=loop_melodic, exclude=["Rest"], n=int(i)).fillna('')
            local_ngrams = pd.concat([local_ngrams, loop_ngrams], sort=True)

        total_unique_ngrams_list = list(filter(lambda x: x != "", list(set(local_ngrams.values.flatten().tolist()))))

        if suggestedPattern:
            matching_unique_ngrams_list = list(map(lambda x: x if ",".join(x).startswith(",".join(suggestedPattern)) else "", total_unique_ngrams_list))
            total_unique_ngrams_list = list(filter(lambda x: x != "", matching_unique_ngrams_list))
            if len(total_unique_ngrams_list) < 1:
                print("No patterns matching the suggestedPattern found")
                return None

        graph_pattern_list = self._createGraphList(total_unique_ngrams_list)

        if arriveAt != None:
            graph_pattern_list = list(filter(lambda x: x[-1] == arriveAt, graph_pattern_list))
            if len(graph_pattern_list) < 1:
                print("No patterns arriving at arriveAt found")
                return None

        for pattern in graph_pattern_list:
            plt.plot(pattern, alpha=0.35, lw=6)
        plt.yticks(np.arange(min(list(map(lambda x: sorted(x)[0], graph_pattern_list))) - 1, max(list(map(lambda x: sorted(x)[-1], graph_pattern_list))) + 1, 1.0))
        plt.xticks(np.arange(0, max(list(map(lambda x: len(x), graph_pattern_list))), 1.0))
        if includeLegend:
            plt.title("Total Number of Patterns: " + str(len(graph_pattern_list)) + "\n Piece Name: " + self.metadata["title"])
        plt.show()

    # fixed helper
    def _getM21HarmonicIntervals(self, againstLow=False, df=None):
            """
            Return m21 interval objects for every pair of intervals in the piece.

            This does all pairs between voices if `againstLow` is `False` (default) or
            each voice against the lowest sounding note if `againstLow` is `True`.
            """
            key = ('M21HarmonicIntervals', againstLow)
            
            # Fixed: Only use cache when df is None (like the melodic version)
            if key not in self.analyses or df is not None:
                if df is None:
                    m21Objs = self._getM21ObjsNoTies()
                else:
                    sampleVal = df.stack(future_stack=True).dropna().iat[0]
                    if isinstance(sampleVal, str):
                        m21Objs = df.map(ImportedPiece._strToM21Obj, na_action='ignore')
                    else:
                        m21Objs = df
                
                pairs = []
                if againstLow:
                    low = self.lowLine()
                    if df is not None:
                        # Fixed: Use the actual df index range, not just first to last
                        low = low.loc[low.index.intersection(df.index)]
                    low = low.apply(lambda val: note.Note(val) if val != 'Rest' else note.Rest())
                    lowIndex = len(m21Objs.columns)
                    combos = [(lowIndex, x) for x in range(len(m21Objs.columns))]
                    m21Objs = pd.concat([m21Objs, low], axis=1)
                else:
                    combos = combinations(range(len(m21Objs.columns) - 1, -1, -1), 2)
                
                for combo in combos:
                    df_combo = m21Objs.iloc[:, list(combo)].dropna(how='all').ffill()
                    ser = df_combo.apply(ImportedPiece._harmonicIntervalHelper, axis=1)
                    # name each column according to the voice names that make up the intervals
                    ser.name = '_'.join((m21Objs.columns[combo[0]], m21Objs.columns[combo[1]]))
                    pairs.append(ser)
                
                if pairs:
                    ret = pd.concat(pairs, axis=1, sort=True)
                else:
                    ret = pd.DataFrame()

                # Fixed: Only cache when df is None (like the melodic version)
                if df is not None:
                    return ret
                else:
                    self.analyses[key] = ret
            
            return self.analyses[key]
    # def _getM21HarmonicIntervals(self, againstLow=False, df=None):
    #     """
    #     Return m21 interval objects for every pair of intervals in the piece.

    #     This does all pairs between voices if againstLow is False (default) or
    #     each voice against the lowest sounding note if againstLow is True.
    #     """
    #     key = ('M21HarmonicIntervals', againstLow)
    #     if key not in self.analyses:
    #         if df is None:
    #             m21Objs = self._getM21ObjsNoTies()
    #         else:
    #             sampleVal = df.stack(future_stack=True).dropna().iat[0]
    #             if isinstance(sampleVal, str):
    #                 m21Objs = df.map(ImportedPiece._strToM21Obj, na_action='ignore')
    #             else:
    #                 m21Objs = df
    #         pairs = []
    #         if againstLow:
    #             low = self.lowLine()
    #             if df is not None:
    #                 low = low.loc[df.index[0]: df.index[-1]]
    #             low = low.apply(lambda val: note.Note(val) if val != 'Rest' else note.Rest())
    #             lowIndex = len(m21Objs.columns)
    #             combos = [(lowIndex, x) for x in range(len(m21Objs.columns))]
    #             m21Objs = pd.concat([m21Objs, low], axis=1)
    #         else:
    #             combos = combinations(range(len(m21Objs.columns) - 1, -1, -1), 2)
    #         for combo in combos:
    #             df = m21Objs.iloc[:, list(combo)].dropna(how='all').ffill()
    #             ser = df.apply(ImportedPiece._harmonicIntervalHelper, axis=1)
    #             # name each column according to the voice names that make up the intervals, e.g. 'Bassus_Altus'
    #             ser.name = '_'.join((m21Objs.columns[combo[0]], m21Objs.columns[combo[1]]))
    #             pairs.append(ser)
    #         if pairs:
    #             ret = pd.concat(pairs, axis=1, sort=True)
    #         else:
    #             ret = pd.DataFrame()

    #         self.analyses[key] = ret
    #     return self.analyses[key]
    # update har to correct caching. etc
    @_records_settings('harmonic', ('kind', 'directed', 'compound', 'againstLow'))
    def harmonic(self, kind='q', directed=True, compound=True, againstLow=False, df=None):
        '''
        Return harmonic intervals for all voice pairs.

        The voice pairs are named 'from the bottom up':  
        the first voice in the pair is lower in the score than the second voice in the pair.
        The two voices separated with an underscore, e.g. "Bassus_Tenor". If `againstLow`
        is `True`, intervals will be measured against the lowest sounding note in the entire score 
        (and not simply relative to the lower voice of the given pair).

        Parameters
        ----------
        kind : str, optional (default 'q')
            Use "q" (default) for diatonic intervals with quality, "d" for
            diatonic intervals without quality, "z" for zero-indexed diatonic
            intervals without quality (i.e. unison = 0, second = 1, etc.), or
            "c" for chromatic intervals. Only the first character is used,
            and it's case insensitive.
        directed : bool, optional (default True)
            Defaults to True which shows that the voice that is lower on the
            staff is a higher pitch than the voice that is higher on the
            staff. This is designated with a "-" prefix.
        compound : bool, optional (default True)
            Whether to use compound (True, default) or simple (False)
            intervals. In the case of simple diatonic intervals, it
            simplifies to within the octave, so octaves don't get simplified
            to unisons. But for semitonal intervals, an interval of an octave
            (12 semitones) does get simplified to a unison (0 semitones).
        againstLow : bool, optional (default False)
            If False (default) harmonic intervals between all pairs of
            voices will be returned. If True harmonic intervals of each
            voice against the lowest sounding note at each moment is
            returned.
        df : pandas.DataFrame, optional
            None (default) is the standard behavior. Pass a df of note and
            rest strings or music21 objects to calculate the harmonic
            intervals in any dataframe.

        Returns
        -------
        pandas.DataFrame
            Harmonic intervals in each pair in the format specified by the
            `kind`, `directed`, and `compound` parameters.
        '''
        kind = kind[0].lower()
        kind = {'s': 'c'}.get(kind, kind)
        _kind = {'z': 'd'}.get(kind, kind)
        settings = (_kind, directed, compound)
        key = ('HarmonicIntervals', kind, directed, compound, againstLow)
        
        # Fixed logic: when df is provided OR key not in cache, compute intervals
        if df is not None or key not in self.analyses:
            _df = self._getM21HarmonicIntervals(againstLow, df)
            _df = _df.map(self._intervalMethods[settings], na_action='ignore')
            if kind == 'z':
                _df = _df.map(ImportedPiece._zeroIndexIntervals, na_action='ignore')
            _df = _df.sort_index()
            
            # Fixed caching logic: only cache when df is None (standard behavior)
            if df is not None:
                return _df  # Return computed result for custom df without caching
            else:
                self.analyses[key] = _df  # Cache result for standard behavior
        
        return self.analyses[key]
    # def harmonic(self, kind='q', directed=True, compound=True, againstLow=False, df=None):
    #     '''
    #     Return harmonic intervals for all voice pairs.

    #     The voice pairs are named with the voice that's lower on the staff given first,
    #     and the two voices separated with an underscore, e.g. "Bassus_Tenor". If againstLow
    #     is True, intervals will be measured against the lowest sounding note.

    #     :param str kind: use "q" (default) for diatonic intervals with quality,
    #         "d" for diatonic intervals without quality, "z" for zero-indexed
    #         diatonic intervals without quality (i.e. unison = 0, second = 1,
    #         etc.), or "c" for chromatic intervals. Only the first character is
    #         used, and it's case insensitive.
    #     :param bool directed: defaults to True which shows that the voice that
    #         is lower on the staff is a higher pitch than the voice that is
    #         higher on the staff. This is desginated with a "-" prefix.
    #     :param bool compound: whether to use compound (True, default) or simple
    #         (False) intervals. In the case of simple diatonic intervals, it
    #         simplifies to within the octave, so octaves don't get simplified to
    #         unisons. But for semitonal intervals, an interval of an octave
    #         (12 semitones) would does get simplified to a unison (0 semitones).
    #     :param bool againstLow: if False (default) harmonic intervals between
    #         all pairs of voices will be returned. If True harmonic intervals of
    #         each voice against the lowest sounding note at each moment is returned.
    #     :param pandas DataFrame df: None (default) is the standard behavior. Pass a
    #         df of note and rest strings or music21 objects to calculate the harmonic
    #         interals in any dataframe.
    #     :returns: `pandas.DataFrame` of harmonic intervals in each pair in the
    #         format specified by the `kind`, `directed`, and `compound` parameters.
    #     '''
    #     kind = kind[0].lower()
    #     kind = {'s': 'c'}.get(kind, kind)
    #     _kind = {'z': 'd'}.get(kind, kind)
    #     settings = (_kind, directed, compound)
    #     key = ('HarmonicIntervals', kind, directed, compound, againstLow)
    #     if df is not None or key not in self.analyses:
    #         _df = self._getM21HarmonicIntervals(againstLow, df)
    #         _df = _df.map(self._intervalMethods[settings], na_action='ignore')
    #         if kind == 'z':
    #             _df = _df.map(ImportedPiece._zeroIndexIntervals, na_action='ignore')
    #         _df = _df.sort_index()
    #         if df is not None:
    #             self.analyses[key] = _df
    #         else:
    #             return _df
    #     return self.analyses[key]

    # helper for sonorities sorting
    
    def _sort_and_join_intervals(self, row):
        unique_intervals = row.unique()
        
        # Convert 'Rest' to None and filter out None values
        cleaned_intervals = [int(interval) if interval != 'Rest' else None for interval in unique_intervals]
        cleaned_intervals = [interval for interval in cleaned_intervals if interval is not None]
        
        # Sort the cleaned notes in descending order
        sorted_intervals = sorted(cleaned_intervals, reverse=True)

        # Omit the last interval (which will be 1)
        sorted_intervals = sorted_intervals[:-1]
        
        return '/'.join(map(str, sorted_intervals))

    @_records_settings('sonority_ngrams', ('ngram_length', 'minimum_beat_strength', 'compound', 'sort'),
                       inherit=())
    def sonority_ngrams(self,
                        ngram_length=4,
                        metadata_choice=True,
                        include_offset=False,
                        include_progress=True,
                        compound=True,
                        sort=False,
                        minimum_beat_strength=0.0,
                        key_sig=False,
                        include_final=False):
        """
        Generate sonority n-grams (plus bassline) in this piece.
        These are complex n-grams that combine the sonority (chord) formed by
        all tones sounding at each moment with the melodic interval formed by
        the low line (bass) of each sonority, joined as 'Low_Sonority'.

        Sonorities on weak beats (beat strength at or below
        `minimum_beat_strength`) can be filtered out.

        CorpusBase.sonority_ngrams runs this on every piece in a corpus.

        Parameters
        ----------
        ngram_length : int (default 4)
            Number of Low_Sonority events in each n-gram.
        metadata_choice : bool (default True)
            Whether to add Composer/Title/Date columns.
        include_offset : bool
            Whether detailIndex should also include each row's raw offset.
        include_progress : bool (default True)
            Whether detailIndex should include the 0-1 progress-through-piece column.
        compound, sort
            Passed through to ImportedPiece.sonorities.
        minimum_beat_strength : float (default 0.0)
            Keep only sonorities on beats stronger than this.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature to the row index
            via detailIndex, alongside Measure/Beat.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving the piece's final tone.

        Returns
        -------
        pd.DataFrame
            One row per n-gram, with Measure, Beat (and Offset, Progress) as
            columns. The settings used are stored in
            `df.attrs['sonority_ngram_settings']`.

        Examples
        --------
        >>> piece = importScore('https://crimproject.org/mei/CRIM_Model_0008.mei')
        >>> son = piece.sonority_ngrams(ngram_length=4)
        """
        bs = self.beatStrengths()
        strong_beat_positions = bs[(bs > minimum_beat_strength).any(axis=1)].index

        son = self.sonorities(sort=sort, compound=compound)
        son = son[son['Sonority'] != '']
        son = son[son.index.isin(strong_beat_positions)]

        low = self.lowLine()
        low = pd.DataFrame(low[low.index.isin(strong_beat_positions)])
        low_mel = self.melodic(end=False, df=low)

        combined = pd.merge(son, low_mel, left_index=True, right_index=True, how='left')
        combined['Low Line'] = combined['Low Line'].fillna('Held')
        combined['Low_Sonority'] = combined['Low Line'] + "_" + combined['Sonority']

        res = self.ngrams(df=combined, n=ngram_length)
        res = self.detailIndex(res, offset=include_offset, progress=include_progress, key_sig=key_sig)
        res = self.numberParts(res)
        if len(res) > 0:
            res['Low_Sonority'] = res['Low_Sonority'].apply(
                lambda x: tuple_to_string(x, separator='_') if isinstance(x, tuple) else x)
        if include_final:
            res['Final'] = self.final()
        if metadata_choice:
            res[['Composer', 'Title', 'Date']] = (self.metadata['composer'], self.metadata['title'],
                                                  self.metadata['date'])
            cols_to_move = ['Composer', 'Title', 'Date']
            res = res[cols_to_move + [c for c in res.columns if c not in cols_to_move]]
        res = res.reset_index()
        # the sonorities/ngrams settings picked up along the way are covered
        # by this method's own settings (recorded by the decorator)
        res.attrs = {}
        return res

    @_records_settings('sonorities', ('kind', 'directed', 'compound', 'sort'), inherit=())
    def sonorities(self, kind='d', directed=True, compound='simple', sort=True):
        """
        Return a dataframe of sonorities that are similar to a continuo part but not reduced.

        There is a sonority observed every time any part in the piece has an attack. The
        `kind`, `directed`, and `compound` parameters are passed unchanged to .harmonic and
        will control the type of intervals used. In all cases Rests are ignored. 
        
        `sort` will sort the values before returning them, and remove duplicates as well as any unisons
        against the lowest line.
        """
        har = self.harmonic(kind=kind, directed=directed, compound=compound, againstLow=True).ffill()
        
        if sort:
            son = har.apply(self._sort_and_join_intervals, axis=1)
        else:
            son = har.apply(lambda row: '/'.join([note for note in row.unique() if note != 'Rest']), axis=1)
        
        son.name = 'Sonority'
        return pd.DataFrame(son)

    def _entry_ngram_helper(self, n):
        """
        This private method is used by the moduleFinder function, which compares
        shared modules across pieces in a corpus.

        The method finds the entries, then uses these locations to determine
        the contrapuntal modules that occur in those places.  Of course the
        contrapuntal modules involve all voices active at given moment, and so not all of them will be the result of the entries themselves.

        """
        entries = self.entries()
        cols = entries.columns.to_list()
        modules = self.ngrams(n=n, held='1', exclude=[], show_both=True)
        combined = entries.join(modules)
        entry_modules = combined.drop(cols, axis=1).dropna(how='all').fillna('')

        return entry_modules

    def _ngrams_offsets_helper(col, _n, offsets):
        """
        Generate a list of series that align the notes from one ngrams according
        to the first or the last note's offset.

        Parameters
        ----------
        col : pandas.Series
            A column that originally contains notes and rests.
        _n : int
            The size of the ngram.
        offsets : str
            We could input 'first' if we want to group the ngrams by their
            first note's offset, 'last' if we want to group the ngram by the
            last note's offset, or 'both' if we want to multi-index on both
            of these simultaneously.

        Returns
        -------
        pandas.DataFrame
            A DataFrame of ngrams sorted by the first or last note's offset,
            or by both with a multi-index.
        """
        if offsets == 'both':
            first = pd.concat([col.shift(-i) for i in range(_n)], axis=1, sort=True)
            last = pd.concat([col.shift(i) for i in range(_n - 1, -1, -1)], axis=1, sort=True)
            mi = pd.MultiIndex.from_arrays([first.index[:-_n + 1], last.index[_n - 1:]], names=['First', 'Last'])
            chunks = first.iloc[:-_n + 1].copy()
            chunks.index = mi
        elif offsets == 'last':
            chunks = pd.concat([col.shift(i) for i in range(_n - 1, -1, -1)], axis=1, sort=True)
        else: # offsets == 'first'
            chunks = pd.concat([col.shift(-i) for i in range(_n)], axis=1, sort=True)
        return chunks

    def _ngramHelper(col, n, exclude, offsets):
        col.dropna(inplace=True)
        if n == -1:
            # get the starting and ending elements of ngrams
            prev, nxt = col.shift(1), col.shift(-1)
            starts = col[(col != 'Rest') & ((prev == 'Rest') | prev.isna())]
            ends   = col[(col != 'Rest') & ((nxt == 'Rest') | nxt.isna())]
            si = tuple(col.index.get_loc(i) for i in starts.index)
            ei = tuple(col.index.get_loc(i) + 1 for i in ends.index)
            if offsets == 'last':
                ind = ends.index
            elif offsets == 'both':
                ind = pd.MultiIndex.from_arrays([starts.index, ends.index], names=['First', 'Last'])
            else: # offsets == 'first'
                ind = starts.index
            vals = [', '.join(col.iloc[si[i]: ei[i]]) for i in range(len(si))]
            ser = pd.Series(vals, name=col.name, index=ind)
            return ser

        chains = ImportedPiece._ngrams_offsets_helper(col, n, offsets)
        if len(exclude):
            chains = chains[chains.apply(lambda row: row.str.contains('|'.join(exclude), regex=True)) == False]
        chains.dropna(inplace=True)
        if col.dtype.name == 'str':
            chains = chains.apply(lambda row: ', '.join(row), axis=1)
        else:
            chains = chains.apply(tuple, axis=1)
        return chains

    @_records_settings('ngrams', ('n', 'exclude', 'interval_settings', 'offsets'), inherit=('df', 'other'))
    def ngrams(self, df=None, n=3, how='columnwise', other=None, held='Held',
                  exclude=['Rest'], interval_settings=('d', True, True), unit=0,
                  offsets='first', show_both=False):
        '''
        Generate n-grams from the given dataframe (df) or from the harmonic and
        melodic intervals of the piece.

        Group sequences of observations in a sliding window "n" events long
        (default n=3). Whether `df` and/or `other` parameters are passed determines
        how the ngrams are assembled. 
        
        When a `df` is passed but no `other` is passed,
        the columns of the `df` are the data source. When both `df` and `other`
        parameters are passed, contrapuntal-module ngrams are generated. 
        
        Similarly,
        if neither `df` nor `other` dataframes are provided, they will be supplied
        according to the interval_settings parameter. These contrapuntal-module
        ngrams are useful to assign specific labels to all 2-voice combinations `n`
        events long. For our ngrams, an "event" is a note or rest in either voice. This
        method accepts the following parameters.

        Parameters:
        df : pandas.DataFrame
            A DataFrame of note and rest strings. If `df` is None, harmonic intervals
            will be supplied by the .harmonic method according to the `interval_settings`
            parameter.
        n : int
            The size of the ngrams. If `n` is set to -1, the longest ngrams at
            all time points excluding subset ngrams will be returned.
        how : str
            This parameter is deprecated. The mode is now determined by what is
            or is not passed as the `df` and `other` parameters.
        other : pandas.DataFrame
            A DataFrame of melodic motions. If provided, the method will return
            contrapuntal-module ngrams. This will also happen if neither `df` nor
            `other` are provided.
        held : str
            The label for when one voice sustains a note while the other voice moves.
            This defaults to "Held" to distinguish between held notes and reiterated ones
            but you may want to pass the way a unison gets labeled in your `other`
            DataFrame (e.g. "P1" or "1").
        exclude : list
            A list of strings that will be used to filter out ngrams that contain any
            of the strings in the list. The default is to exclude rests and most likely
            you will want to leave this setting as is.
        interval_settings : tuple
            A tuple of settings that will be passed to the .harmonic and .melodic
            methods if `df` and `other` are not provided. The first item in the tuple
            is the kind of interval to use. The second item is whether to use directed
            intervals. The third item is whether to use compound intervals.
        unit : int or float
            If you want to measure the intervals at a regular durational interval,
            pass the desired regular durational interval as an integer or float.
        offsets : str
            If "first" is selected (default option), the returned ngrams will be
            grouped according to their first notes' offsets, while if "last" is
            selected, the returned ngrams will be grouped according to the last
            notes' offsets. You can also set offsets to "both" in which case a
            dataframe with a multi-index of both the starting and ending offsets
            will be returned.
        show_both : bool
            If True, the melodic motion of both voices in contrapuntal modules are
            shown. If False, only the melodic motion of the lower voice is shown.
            This added information is needed to disambiguate some complex contrapuntal
            modules.

        When a dataframe is passed as `df` and nothing is given for `other`, this
        is the simple case where the events in each column of the `df` DataFrame
        are grouped at the offset of the first event in the window. For example,
        to get 4-grams of melodic intervals:

        ```python
        ip = ImportedPiece('path_to_piece')
        ngrams = ip.ngrams(df=ip.melodic(), n=4)
        ```

        For the "module" mode (interval successions) you must either pass dataframes
        to both `df` and `other`, or leave both as None (default). In
        this case, if the `df` or `other` parameters are left as None, they will
        be replaced with the current piece's harmonic and melodic intervals
        respectively. These intervals will be formed according to the
        `interval_settings` argument, which gets passed to the melodic and
        harmonic methods (see those methods for an explanation of those
        settings). This makes it easy to make contrapuntal-module ngrams, e.g.:

        ```python
        ip = ImportedPiece('path_to_piece')
        ngrams = ip.ngrams()
        ```

        There is a special case for "open-ended" module ngrams. Set `n=1` and the
        module ngrams will show the vertical interval between two voices,
        followed by the connecting melodic interal in the lower voice, but not
        the next harmonic interval. Open-ended module ngrams can be useful if
        you want to see how long the imitation in two voice parts goes on for.

        Another special case is when `n` is set to -1. This finds the longest
        ngrams at all time points excluding subset ngrams. The returned
        dataframe will have ngrams of length varying between 1 and the longest
        ngram in the piece.

        If you want want "module" ngrams taken at a regular durational interval,
        you can omit passing `df` and `other` dataframes and instead pass the
        desired `interval_settings` and an integer or float for the `unit`
        parameter. See the `.regularize` documentation for how to use this
        parameter. Here's an example that will generate contrapuntal-module
        ngrams at regular minim (half-note) intervals.

        ```python
        ip = ImportedPiece('path_to_piece')
        ngrams = ip.ngrams(unit=2)
        ```

        Otherwise, you can give specific `df` and/or `other` DataFrames in which
        case the `interval_settings` parameter will be ignored. Also, you can
        use the `held` parameter to be used for when the lower voice sustains a
        note while the upper voice moves. This defaults to "Held" to distinguish
        between held notes and reiterated notes in the lower voice, but if this
        distinction is not wanted for your query, you may want to pass the way a
        unison gets labeled in your `other` DataFrame (e.g. "P1" or "1").

        The `show_both` parameter controls whether the melodic motion of both
        voices in contrapuntal modules are shown. If `True`, the melodic motions of
        the two voices appear with a colon between them in the format lower:upper
        e.g. "3_-2:1, 4_1:-2, 3_-5:2, 8". This is needed for the detection of
        cadential voice function evasion by dropout and also to be able to detect
        which voice attacks at a dissonance.
        '''
        if df is not None and other is None:
            how = 'columnwise'
        elif (df is not None and other is not None) or (df is None and other is None):
            how = 'modules'
        if how == 'columnwise':
            return df.apply(ImportedPiece._ngramHelper, args=(n, exclude, offsets))
        if df is None:
            df = self.harmonic(*interval_settings)
            if unit:
                df = self.regularize(df, unit)
        if other is None:
            other = self.melodic(*interval_settings, unit=unit)
        cols = []
        other = other.fillna(held)
        if '_' not in df.columns[0] and 'Sonority' != df.columns[0]:  # df is not a pair of voices, but rather info about 1 voice at a time
            _df = df.map(str, na_action='ignore')
            _other = other.map(str, na_action='ignore')
            ret = _df + '_' + _other
            return self.ngrams(df=ret, n=n, exclude=exclude, offsets=offsets)
        for pair in df.columns:
            if pair == 'Sonority':
                lowerVoice = other.columns[0]
                lowerMel = other.iloc[:, 0].copy()
            else:
                lowerVoice, upperVoice = pair.split('_')
                lowerMel = other[lowerVoice].copy()
            if show_both and 'Rest' not in exclude:
                lowerMel += ':' + other[upperVoice]
            # can't use pd.concat here because of an issue with pandas, maybe a bug
            combo = pd.DataFrame(lowerMel).join(df[pair], how='outer')
            combo.dropna(subset=(pair,), inplace=True)
            filler = held + ':' + held if show_both else held
            combo[lowerVoice] = combo[lowerVoice].fillna(filler)
            combo.insert(loc=1, column='Joiner', value=', ')
            combo['_'] = '_'
            if n == -1:
                har = df[pair].dropna()
                prev, nxt = har.shift(1), har.shift(-1)
                starts = har[(har != 'Rest') & ((prev == 'Rest') | prev.isna())]
                ends   = har[(har != 'Rest') & ((nxt == 'Rest') | nxt.isna())]
                starts.dropna(inplace=True)
                ends.dropna(inplace=True)
                si = tuple(har.index.get_loc(i) for i in starts.index)
                ei = tuple(har.index.get_loc(i) + 1 for i in ends.index)
                col = [''.join([cell for row in combo.iloc[si[i]: ei[i]].values  # second loop
                                         for cell in row][2:-1])  # innermost loop
                       for i in range(len(si))]  # outermost loop
                col = pd.Series(col)
                if offsets == 'last':
                    col.index = ends.index
                elif offsets == 'both':
                    col.index = pd.MultiIndex.from_arrays([starts.index, ends.index], names=['First', 'Last'])
                else: # offsets == 'first'
                    col.index = starts.index
            else:  # n >= 1
                lastIndex = -1
                if n == 1:
                    lastIndex = -3
                    n = 2
                combo = ImportedPiece._ngrams_offsets_helper(combo, n, offsets)
                col = combo.iloc[:, 2:lastIndex].dropna().apply(lambda row: ''.join(row), axis=1)
                if exclude:
                    mask = col.apply(lambda cell: all([excl not in cell for excl in exclude]))
                    col = col[mask]
            col.name = pair
            cols.append(col)
        # in case piece has no harmony and cols stays empty
        if cols:
            ret = pd.concat(cols, axis=1, sort=True)
            # modules: pass on the harmonic and melodic settings used (the
            # decorator adds this method's own)
            ret.attrs = {SETTINGS_KEY: {**get_settings(other), **get_settings(df)}}
            return ret
        else:
            return pd.DataFrame()

    def ic(self, module, generic=False, df=None):
        '''
        Invertible Counterpoint and Double Counterpoint Finder. 

        This method takes a string of a module and finds all the instances of
        that module at any level of inversion. The module is an interval
        succession in the format of what you get from the `.ngrams()`method.
        Specifically, you would need to show melodic motion of both voices,
        which you can do by running the `.ngrams()`method with these
        parameters: `exclude=[], show_both=True, held=1, interval_settings('d', True, True)`

        In this method, Invertible Counterpoint is where we have a repetition of
        the given module but where the upper and lower melodies have been exchanged.
        Double Counterpoint is when the module repeats and the melody of each
        part is the same as before, but the harmonic intervals are all off by a
        given amount. This is like Invertible Counterpoint, but the parts have
        not actually crossed.

        Examples
        --------
        ```python
        piece.ic('7_1:-2, 6_-2:2, 8')
        ```

        Notice that the intervals used must be diatonic and without quality.

        The `generic` setting changes the output from the different interval
        successions observed that are at some level of invertible counterpoint
        from the passed module, to a generic form where the level of invertible
        counterpoint is given. This is particularly useful if you want to
        compare how invertible counterpoint is used as a technique among
        different pieces.
        '''
        har_regex = '[^_]*'
        target1, target2 = [], []
        chunks = module.split(', ')
        for chunk in chunks:
            if '_' not in chunk:
                target1.append(har_regex)
                target2.append(har_regex)
                break
            temp = re.split('_|:', chunk)
            mel1 = temp[1]
            mel2 = temp[2]
            target1.append('{}_{}:{}'.format(har_regex, mel1, mel2))
            target2.append('{}_{}:{}'.format(har_regex, mel2, mel1))
        target1 = ', '.join(target1)
        target2 = ', '.join(target2)
        _n = 1 + module.count(',')
        if df is None:
            ngrams = self.ngrams(n=_n, held='1', exclude=[], show_both=True)
        else:
            ngrams = df.copy()
        mask1 = ngrams.apply(lambda row: row.str.contains(target1, regex=True))
        mask2 = ngrams.apply(lambda row: row.str.contains(target2, regex=True))
        if not generic:
            return ngrams[(mask1 | mask2)].dropna(how='all')
        else:
            reference_int = int(module.rsplit(' ', 1)[-1])
            prefix = 'DBL'
            def _icHelper(repetition):
                '''
                Helper function to calculate the level of invertible counterpoint at which
                a repetition is found. This only gets used when the `generic` setting of
                .ic() is set to True.
                '''
                last_har_int = int(repetition.rsplit(' ', 1)[-1])
                if (module == repetition) or (reference_int % 7 == last_har_int % 7 and reference_int > 0 and last_har_int > 0):
                    return 'Repeat'
                if prefix == 'DBL':
                    val = last_har_int - reference_int
                    if val > 0:
                        val += 1
                    else:
                        val -= 1
                elif ((last_har_int > 0 and reference_int > 0) or (last_har_int + reference_int < 0)):
                    val = last_har_int + reference_int - 1
                else:
                    val = last_har_int + reference_int + 1
                return '{}@{}'.format(prefix, val)
            res1 = ngrams[mask1].dropna(how='all').map(_icHelper, na_action='ignore')
            prefix = 'IC'
            res2 = ngrams[mask2].dropna(how='all').map(_icHelper, na_action='ignore')
            res1.update(res2)
            return res1

    def _cvf_helper(self, row, df):
        '''
        Assign the cadential voice function of the lower and upper voices in
        each pair to their respective part name columns. This allows any label from
        any pair to overwrite the label from a previous pair. The one exception is
        that a Cantizans can't overwrite an Altizans, and if it tries to, the
        accompanying Bassizans gets rewritten to be a Qunitizans.'''
        if (row.name in df.index and 'A' in df.loc[(slice(None), row.name[1]), row.UpperVoice].values
            and row.LowerCVF == 'B' and row.UpperCVF == 'C'):
            df.loc[row.name, [row.LowerVoice, row.UpperVoice]] = ('Q', 'A')
        elif (row.name in df.index and 'A' in df.loc[(slice(None), row.name[1]), row.LowerVoice].values
            and row.LowerCVF == 'C' and row.UpperCVF == 'B'):
            df.loc[row.name, [row.LowerVoice, row.UpperVoice]] = ('A', 'Q')
        elif (row.name in df.index and 'A' in df.loc[(slice(None), row.name[1]), row.UpperVoice].values
            and row.UpperCVF == 'C'):
            df.loc[row.name, [row.LowerVoice, row.UpperVoice]] = (row.LowerCVF, 'A')
        else:
            df.loc[row.name, [row.LowerVoice, row.UpperVoice]] = (row.LowerCVF, row.UpperCVF)

    def _cvf_disambiguate_h(self, row):
        '''
        The 'h' label is used internally to help reduce the amount of false
        positives we get with unprepared 4ths. They are either removed or
        replaced with 'b' labels if they seem to be evaded bassizans cvfs.'''
        if not row.empty and 'h' in row.values:  # h is for potential evaded bassizans that gets confused with a chanson idiom
            if len(row.dropna()) > 2:
                row.replace('h', 'b', inplace=True)
            else:
                row.replace(('C', 'h'), np.nan, inplace=True)
        return row

    def _cvf_simplifier(self, row):
        '''
        Reduce the cadential voice function labels to only what is needed for
        classification. These changes are done on a copy of the cvf table, so
        they don't impact the cvf results. This just makes it simpler to write
        cadenceLabels.'''
        if 't' in row.values and 'T' in row.values:
            row = row.replace('t', np.nan)
        if 'B' in row.values or 'b' in row.values:
            row = row.replace(('t', 'T', 'u', 'x', 'z'), np.nan)
        return row

    def _cadential_pitch(self, row, nr):
        '''
        Return a column of the pitch cadenced to. This is considered to be the
        note the Cantizans cadences to, or if there is no Cantizans, the note
        the Altizans cadences to.'''
        if 'C' in row.values:
            return nr.at[row.name, row.index[np.where(row == 'C')[0][0]]][:-1]
        elif 'A' in row.values:
            return nr.at[row.name, row.index[np.where(row == 'A')[0][0]]][:-1]

    def cvfs(self, keep_keys=False, offsets='last'):
        '''
        Return a dataframe of cadential voice functions in the piece. If
        `keep_keys` is set to True, the ngrams that triggered each CVF pair
        will be shown in additional columns in the table. If `offsets='last'`
        (default) the last offset of the cvfs will be shown. If offsets is
        set to anything else the table will be returned with a multi-index
        for First and Last offsets for the module patterns.

        Each CVF is represented with a single-character label as follows:

        Realized Cadential Voice Functions:

        * "C": cantizans motion up a step (can also be ornamented e.g. Landini)
        * "T": tenorizans motion down a step (can be ornamented with anticipations)
        * "B": bassizans motion up a fourth or down a fifth
        * "A": altizans motion, similar to cantizans, but cadences to a fifth
            above a tenorizans instead of an octave
        * "L": leaping contratenor motion up an octave at the perfection
        * "P": plagal bassizans motion up a fifth or down a fourth
        * "Q": quintizans, like a tenorizans, but resolves down by fifth or up by
            fourth to a fourth below the goal tone of a cantizans or an octave
            below the goal tone of an altizans
        * "S": sestizans, occurring in some thicker 16th century textures, this is
            where the agent against the cantizans is already the cantizans' note
            of resolution (often results in a simultaneous false relation); the
            melodic motion is down by third at the moment of perfection

        Evaded Cadential Voice Functions:

        * "c": evaded cantizans when it moves to an unexpected note at the perfection
        * "t": evaded tenorizans when it goes up by step at the perfection
        * "b": evaded bassizans when it goes up by step at the perfection
        * "u": evaded bassizans when it goes down by third at the perfection
        (there are no evaded labels for the altizans, plagal bassizans leaping
        contratenor CVFs)
        * "s": evaded sestizans when it resolves down by second

        Abandoned Cadential Voice Functions:
        
        * "x": evaded bassizans motion where the voice drops out at the perfection
        * "y": evaded cantizans motion where the voice drops out at the perfection
        * "z": evaded tenorizans motion where the voice drops out at the perfection

        The way these CVFs combine determines which cadence labels are assigned
        in the `.cadences()` method.
        '''
        if len(self._getPartNames()) < 2:
            return pd.DataFrame()
        key = ('CVF', keep_keys, offsets)
        if key in self.analyses:
            return self.analyses[key].copy()
        cadences = _getCVFTable()
        cadences['N'] = cadences.index.map(lambda i: i.count(', ') + 1)
        harmonic = self.markFourths()
        melodic = self.melodic('d', True, False)
        ngrams = {n: self.ngrams(how='modules', df=harmonic, other=melodic, n=n, offsets='both',
                  held='1', exclude=[], show_both=True).stack() for n in cadences.N.unique()}
        hits = [ser[ser.str.contains('|'.join(cadences[cadences.N == n].index), regex=True)]
                for n, ser in ngrams.items() if not ser.empty]
        if not hits:
            # no cadential n-gram patterns of any length were even possible
            # for this piece (e.g. too short), so there's nothing to concat
            return pd.DataFrame()
        hits = pd.concat(hits)
        hits.sort_index(level=1, inplace=True)
        hits = hits[~hits.index.duplicated('last')]
        if keep_keys:
            ngramKeys = hits.unstack(level=-1)
        hits.name = 'Ngram'
        df = pd.DataFrame(hits)
        df['Pattern'] = df.Ngram.replace(cadences.index, cadences.index, regex=True)
        df = df.join(cadences, on='Pattern')
        voices = [pair.split('_') for pair in df.index.get_level_values(2)]
        # When there are no cadential-pattern hits at all, `voices` is `[]`,
        # whose shape (0,) doesn't broadcast into the 2 target columns the
        # way a list of 2-element lists does; building a DataFrame first
        # keeps both the empty and non-empty cases working the same way.
        df[['LowerVoice', 'UpperVoice']] = pd.DataFrame(voices, index=df.index, columns=['LowerVoice', 'UpperVoice'])
        df.index = df.index.droplevel(2)
        cvfs = pd.DataFrame(columns=self._getPartNames(), index=pd.MultiIndex.from_arrays([[], []], names=df.index.names))
        if len(df):
            # `DataFrame.apply(axis=1)` on a 0-row df still calls the function
            # once with a dummy all-NaN row to infer the result dtype. Since
            # `_cvf_helper` mutates `cvfs` in place via `row.LowerVoice`/
            # `row.UpperVoice` (both NaN on the dummy row), that phantom call
            # would otherwise inject two spurious NaN-named columns into
            # `cvfs`, which later breaks `numberParts` (columns must be str).
            df.apply(func=self._cvf_helper, axis=1, args=(cvfs,))
        cvfs = cvfs.apply(self._cvf_disambiguate_h, axis=1).dropna(how='all')
        cvfs = cvfs.astype('object', copy=False)
        mel = self.melodic('c', True, True)
        for _index in cvfs.index:
            for _voice in cvfs.columns:
                if cvfs.at[_index, _voice] == 'x' and mel.at[_index[1], _voice] in ('5', '-7'):
                    cvfs.at[_index, _voice] = 'B'
                    continue
                if cvfs.at[_index, _voice] == 'y' and mel.at[_index[1], _voice] in ('1', '2'):
                    cvfs.at[_index, _voice] = 'C'
                    continue
                if cvfs.at[_index, _voice] == 'z' and mel.at[_index[1], _voice] in ('-1', '-2'):
                    cvfs.at[_index, _voice] = 'T'
        if keep_keys:
            cvfs = pd.concat([cvfs, ngramKeys], axis=1, sort=True)
        if offsets == 'last' and len(cvfs.index.levels) > 1:
            cvfs = self.condenseMultiIndex(cvfs)
        self.analyses[key] = cvfs
        return cvfs.copy()

    def condenseMultiIndex(self, df, to_drop=0):
        '''
        Take a df with a 'First' and 'Last' multi-index and return a copy condensed such that 
        the `to_drop` index is dropped.
        '''
        if isinstance(df, pd.core.series.Series):
            df = pd.DataFrame(df)
        if df.index.nlevels < 2:
            ret = df.copy()
        else:
            ret = df.droplevel(to_drop)
        dup_mask = ret.index.duplicated()
        dups = ret.index[dup_mask]
        ret = ret[~dup_mask]
        for dup in dups:
            filled = df.loc[(slice(None), dup), :].infer_objects(copy=False).ffill()
            ret.loc[dup, :] = filled.iloc[-1, :].values
        return ret

    def morleyCadences(self):
        '''
        Return a dataframe of the places where there appear to be patient-type melodies. These
        moments are labeled with "Morley Cadence" as they match Morley's definition of a cadence
        which is a one-voice melodic pattern.
        '''
        nr = self.notes(combineUnisons=True)
        mel = self.melodic(kind='d', end=True, df=nr)
        mel_ng = self.ngrams(n=2, df=mel, offsets='last')
        mel2_matches = mel_ng.map(lambda cell: cell == ('-2', '2'), na_action='ignore').replace(False, np.nan).dropna(how='all')
        bs = self.beatStrengths().reindex_like(nr)
        bs_ng = self.ngrams(n=3, df=bs, exclude=[], offsets='last')
        bs_ng = bs_ng.reindex_like(mel_ng)
        bs2_matches = bs_ng.map(lambda cell: cell[0] < cell[2] > cell[1], na_action='ignore').replace(False, np.nan).dropna(how='all')
        # C-B-A-B-C
        mel4_ng = self.ngrams(n=4, df=mel, offsets='last')
        mel4_matches = mel4_ng.map(lambda cell: cell == ('-2', '-2', '2', '2'), na_action='ignore').replace(False, np.nan).dropna(how='all')
        bs4_ng = self.ngrams(n=5, df=bs, exclude=[], offsets='last')
        bs4_ng = bs4_ng.reindex_like(mel4_ng)
        bs4_matches = bs_ng.map(lambda cell: all([cell[-1] > val for val in cell[:-1]]), na_action='ignore').replace(False, np.nan).dropna(how='all')
        
        res = pd.DataFrame().reindex_like(bs_ng).astype(object)
        res[bs2_matches & mel2_matches] = 'Morley Cadence'
        res4 = pd.DataFrame().reindex_like(bs4_ng).astype(object)
        res4[bs4_matches & mel4_matches] = 'Morley Cadence'
        res.update(res4)        
        return res.dropna(how='all')

    def morleyCloses(self):
        """
        Return "closes" according to Morley, which are normally called cadences. This
        method uses a harmonically based definition of a cadence. A close is observed
        if the harmony goes from a root position triad to another root position triad
        a fifth lower at the same time as a `morleyCadence` event is observed."""
        mcads = self.morleyCadences()
        mcad = pd.Series(True, index=mcads.index, name='MCad')
        sons = self.sonorities()
        low = pd.DataFrame(self.lowLine())
        lowMel = self.melodic(end=True, kind='d', df=low)
        progressions = self.ngrams(df=sons, other=lowMel, n=2, offsets='last', held='1')
        data = pd.concat([progressions, mcad], axis=1, sort=True).dropna(subset=('MCad',))
        res = data.Sonority.str.match('(7/5/3|7/3|5/3|3)_(-5|4), (3|)')
        res = res[res].astype(object)
        res.name = 'Close'
        res.iloc[:] = 'Close'
        return pd.DataFrame(res)

    @_records_settings('cadences', ('keep_keys', 'voice_detail', 'key_sig', 'include_final'), inherit=())
    def cadences(self, keep_keys=False, voice_detail=False, key_sig=False, include_final=False):
        """
        Analyzes the realized, evaded, and abandoned cadences in the score and returns
        a DataFrame with the results.

        This method identifies the cadences in the score based on the contrapuntal voice
        functions (CVFs) and melodic intervals. It also includes additional contextual
        information about the cadences to facilitate filtering and further analysis.
        The information in each column is as follows (in order of their appearance):

        * Pattern: Only visible if `keep_keys` is set to `True`. This column shows the
        combination of cadential voice functions and chromatic intervals (of the
        Cantizans, Tenorizans, and Altizans cvfs) that triggered this cadence
        observation.

        * Key: Only visible if `keep_keys` is set to `True`. This column shows the
        regex string used to match the Patterns found with those in the cadenceLabels.csv
        file.

        * CadType: This column shows the type of cadence that was observed. These can
        be these can be realized, evaded, or abandoned. If fully realized, the cadence
        will have no additional descriptor, but "Evaded" and "Abandoned" are labelled
        as such. The cadence types recognized are "Authentic", "Phrygian", "Leaping
        Contratenor", "Clausula Vera", "Phrygian Clausula Vera", "Altizans Only",
        "Phrygian Altizans", "Double Leading Tone", "Quince", and "Reinterpreted".
        The "Quince" cadence is rare and typically only happens in thicker textures
        with a "Quinta pars". It is like a Clausula Vera with the Tenorizans voice
        typically above the Cantizans voice, but the Tenorizans moves up by a fourth
        or down by a fifth at the perfection such that the Cantizans and Tenorizans
        arrive a perfect fifth. The very rare "Reinterpreted" cadence initially sounds
        like it will be an authentic type because one pair of voices can be understood
        as a Cantizans-Bassizans pair. But then Tenorizans below what sounded like a
        Bassizans causes the Cantizans to be reinterpreted as an Altizans, and the
        Bassizans to be reinterpreted as a Quintizans CVF, hence the name "Reinterpreted".

        * LeadingTones: The number of leading tones (i.e. semitones) as notated in the
        score. These can be from the Cantizans, Tenorizans, or Altizans. If the CVF
        that would normally have the leading tone (usually the Cantizans) is evaded or
        abandoned, the basic melodic movement is no longer fulfilled so this measurement
        doesn't apply and a -1 is given. 0 shows that no leading tone is notated in the
        score, so these places are likely candidates for adding editorial ficta.

        * CVFs: The cadential voice functions condensed into one string, following the
        order in which they appear in the voice parts, starting with the uppermost voice.
        Thus CB means the cantizans is above the bassizans, and TC means the tenorizans
        is above the cantizans (in terms of staff positions). For an explanation of the
        symbols see cvfs documentation. Uppercase CVFs are realized, lowercase are evaded
        or abandoned. However, the presence of evaded or abandoned CVFs does not
        necessarily mean the cadence is evaded or abandoned.

        * PartMap: Only visible if `voice_detail` is set to True. A dict mapping each CVF
        letter in the "CVFs" column to the staff position(s) (1 = highest voice, per
        `numberParts`) of the voice(s) that performed it, e.g. {'T': ['1'], 'C': ['2'],
        'B': ['4']}. Values are lists because two voices can occasionally share a role
        letter in one cadence. Staff positions are used rather than voice names so the
        result stays comparable across pieces with different voice naming conventions.

        * Low: The pitch of the lowest sounding note at the perfection.

        * RelLow: The lowest pitch of each cadence shown as an interval measured against
        the final. Speaking of which, you can get the final of a piece with the .final()
        method. Looking at lowest sounding pitch of cadences relative to the final
        makes it easier to compare the modal procedure of pieces that are in different
        modes and/or transposed.

        * Tone: Similar to the "Low" column, the "Tone" is the goal tone of the cantizans
        (or altizans if there is no cantizans) respectively. This is usually the same
        pitch class as the "Low" column, but not always. This is NaN if the cadence has
        an evaded or abandoned Cantizans CVF.

        * RelTone: The cadential tone from the "Tone" column shown as an interval
        measured against the final. This is similar to the "RelLow" column, but for the
        cadential tone instead of the lowest sounding pitch. Looking at cadential tones
        relative to the final makes it easier to compare the modal procedure of pieces
        that are in different modes and/or transposed.

        * TSig: The prevailing time signature (as encoded in the score) at the
        perfection. This can be useful to look at cadences in different
        mensurations/meters, particularly comparing binary vs. ternary situations.

        * Measure: The measure number at the perfection.

        * Beat: The beat number at the perfection.

        * Sounding: How many voices are sounding at the perfection. Note that this
        count includes voices that did not have a CVF role in the cadence, and ones
        that only started or entered at the perfection.

        * Progress: The progress toward the end of the piece measured 0-1 where 0 is
        the very beginning of the piece and 1 is the time point of the last attack in
        the piece. This is particularly useful if you want to compare cadences in
        different pieces, especially if they are of different lengths. For example,
        a "Progress" value of 0.5 will always be at the halfway point of a piece, no
        matter how long or short the piece is.

        * SinceLast: The time in quarter notes since the last cadence. The first
        cadence's SinceLast time is the time since the beginning of the piece. An
        unusually high value here could suggest that the prior cadence was particularly
        conclusive, and that a less broken-up stretch of counterpoint follwed it.
        Alternatively a high value could mean that a cadence is being missed within
        the "SinceLast" number of quarter notes just prior to the cadence in question.

        * ToNext: The time in quarter notes to the next cadence. The last cadence's
        ToNext time is the time to the end of the piece. An unusually high value here
        could suggest that this cadence is particularly conclusive, and that a less
        broken-up stretch of counterpoint follows it. Alternatively a high value
        could mean that a cadence is being missed within the "ToNext" number of
        quarter notes just after the cadence in question.

        * KeySig: Only visible if `key_sig` is set to True. The prevailing system key
        signature at the perfection (music21 .sharps convention: positive = number of
        sharps, negative = number of flats, 0 = none). See ImportedPiece.keySignatures.

        * Final: Only visible if `include_final` is set to True. The piece's final tone
        (from ImportedPiece.final()), repeated on every row. Useful for corpus studies
        that group or filter cadences by mode/final.

        Parameters
        ----------
        keep_keys : bool, optional
            If True, the returned DataFrame includes the 'Pattern' and 'Key' columns.
            Note that this 'Key' is not a musical key/key-signature -- it's the regex
            string used internally to match cadence Patterns against cadenceLabels.csv,
            i.e. a lookup key for cadence-type classification. If False (default),
            these columns are dropped from the DataFrame.
        voice_detail : bool, optional
            If True, the returned DataFrame includes the 'PartMap' column. If False
            (default), this column is dropped from the DataFrame.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column with the prevailing system key signature
            (music21 .sharps convention) at each cadence's perfection. Defaults to
            False to keep existing output unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column with the piece's final tone, repeated on
            every row. Defaults to False to keep existing output unchanged.

        Returns
        -------
        pandas.DataFrame
            A DataFrame where each row represents a cadence. The first three columns
            are Composer, Title and Date (from the source file). The others provide details
            about the cadence, including the CVFs, melodic intervals, measure, beat,
            time signature, sounding pitch, progress, lowest pitch, and relative pitches
            (plus key signature and/or final, if requested).

        Notes
        -----
        This method caches the result in the `analyses` attribute of the `Score` object
        to avoid recomputing the cadences if the method is called again with the same parameters.
        """
        # key_sig/include_final change which columns get computed, so (unlike
        # keep_keys/voice_detail, which just drop columns post-hoc) they must be
        # part of the cache key -- otherwise a cached call without them would be
        # silently reused for a later call requesting them, and vice versa.
        memo_key = ('Cadences', key_sig, include_final)

        def _finish(labels):
            # works on a copy so the cached result is never altered
            labels = labels.copy()
            if not keep_keys:
                labels = labels.drop(['Pattern', 'Key'], axis=1)
            if not voice_detail:
                labels = labels.drop(['PartMap'], axis=1)
            # add piece metadata, as voice_ranges and melodic_species do, so the
            # result can go straight to visualizations.cadence_radar etc.
            labels.insert(0, 'Composer', self.metadata['composer'])
            labels.insert(1, 'Title', self.metadata['title'])
            labels.insert(2, 'Date', self.metadata['date'])
            return labels

        if memo_key in self.analyses:
            return _finish(self.analyses[memo_key])

        cvfs = self.cvfs(offsets='last')
        mel = self.melodic('c', True, True)
        mel = mel[cvfs.notnull()].dropna(how='all')
        if len(cvfs.index):
            _cvfs = cvfs.apply(self._cvf_simplifier, axis=1)
            _cvfs.replace(['Q', 's', 'S'], np.nan, inplace=True)
        else:
            _cvfs = cvfs.copy()
        mel = mel[_cvfs.isin(list('ACTctu'))].reindex_like(_cvfs).fillna('')
        cadKeys = _cvfs + mel
        keys = cadKeys.apply(lambda row: ''.join(row.dropna().sort_values().unique()), axis=1)
        keys.name = 'Pattern'
        keys = pd.DataFrame(keys)
        cadDict = _getCadenceTable()
        keys['Key'] = keys.Pattern.replace(cadDict.index, cadDict.index, regex=True)
        labels = keys.join(cadDict, on='Key')
        labels['CVFs'] = cvfs.apply(lambda row: ''.join(row.dropna()), axis=1)

        # map each CVF letter (as it appears in "CVFs") to the staff position(s) of the
        # voice(s) that performed it, e.g. {'T': ['1'], 'C': ['2'], 'B': ['4']}
        cvfs_numbered = self.numberParts(cvfs)
        def _cvf_role_map(row):
            roles = {}
            for part, cell in row.dropna().items():
                roles.setdefault(cell[0], []).append(part)
            return roles
        labels['PartMap'] = cvfs_numbered.apply(_cvf_role_map, axis=1)

        detailed = self.detailIndex(labels, measure=True, beat=True, offset=True, t_sig=True, key_sig=key_sig,
            sounding=True, progress=True, lowest=True)
        # NEW: check for Rest and remove that row in detailed and labels
        # temp reset of index for value check
        det_reset = detailed.reset_index()
        # index of "Rest" rows
        index_rest = det_reset.loc[det_reset['Lowest'] == 'Rest'].index.tolist()
        # Filter out rows where the fifth level (now a column after reset) contains 'Rest'
        det_filtered = det_reset[~det_reset['Lowest'].str.contains('Rest')]
        # set index back to what it was
        detailed = det_filtered.set_index(detailed.index.names)

        # filter out corresponding row from Labels df
        # temp reset of index
        labels_reset = labels.reset_index()
        # remove corresponding rows that have rests in the detailed DF, based on stored index_rest
        labels_filtered = labels_reset.drop(index_rest, axis=0)
        # put labels back to previous index
        labels = labels_filtered.set_index(labels.index.names)

        # Named (rather than positional) level lookups, since the `key_sig` column
        # inserts an extra index level between TSig and Sounding when requested.
        labels['Low'] = detailed.index.get_level_values('Lowest').values
        final = note.Note(self.final())
        labels['RelLow'] = labels.Low.apply(lambda x: ImportedPiece._qualityDirectedCompound(interval.Interval(final, note.Note(x))))
        nr = self.notes()
        if len(labels.index):
            labels['Tone'] = cvfs.apply(self._cadential_pitch, args=(nr,), axis=1)
        else:
            labels['Tone'] = []
        # Tone (and thus RelTone) is NaN when the Cantizans CVF is evaded/abandoned
        # (see docstring); guard note.Note(x) against that, since some music21
        # versions raise instead of tolerating a NaN pitch name.
        labels['RelTone'] = labels.Tone.apply(
            lambda x: ImportedPiece._qualityDirectedSimple(interval.Interval(final, note.Note(x))) if pd.notna(x) else np.nan
        )
        labels.RelTone = labels.RelTone[labels.Tone.notnull()]
        labels.Tone = labels.Tone.fillna(np.nan)
        labels['TSig'] = detailed.index.get_level_values('TSig').values
        if key_sig:
            labels['KeySig'] = detailed.index.get_level_values('KeySig').values
        labels['Measure'] = detailed.index.get_level_values('Measure').values
        labels['Beat'] = detailed.index.get_level_values('Beat').values
        labels['Offset'] = detailed.index.get_level_values('Offset').values
        labels['Sounding'] = detailed.index.get_level_values('Sounding').values
        labels['Progress'] = detailed.index.get_level_values('Progress').values
        if include_final:
            labels['Final'] = self.final()
        ndx = labels.index.to_series()
        labels['SinceLast'] = ndx - ndx.shift(1)
        if len(labels.index):
            labels.iat[0, -1] = labels.index[0]
        labels['ToNext'] = labels['SinceLast'].shift(-1)
        if len(labels.index):
            labels.iat[-1, -1] = self.score.highestTime - labels.index[-1]
        self.analyses[memo_key] = labels
        return _finish(labels)

    # cadence RADAR plots:

    def cadenceRadarPlot(self, combinedType=False, sounding=None, displayAll=True, customOrder=None, renderer="iframe"):

        '''
        Parameters Overview:

        * combinedType: if set to True, the Cadences would be classified based on both their Type and Tone. If set to False, only Tone will be used. False by default
        * sounding: specify how many voices are sounding (optional). Takes an integer input. Set to None by default
        * displayAll: if set to True, the chart will display all pitches in the Default (Fifth) or Custom order
        * customOrder: the custom order parameter. Takes in a List of Strings
        * renderer: specify what renderer to be used for the plot (options include but are not limited to "svg", "iframe", "png", "notebook" etc

        Examples
        --------
        ```python
        cadenceRadarPlot(combinedType=False, displayAll=True, renderer="iframe")
        ```
        '''
    # defining the Default display order
        order_array = ["D", "A", "E", "B", "F#", "Db", "Ab", "Eb", "Bb", "F", "C", "G"]

        # accepting a custom order
        if customOrder != None:
            order_array = customOrder

        # getting cadences
        local_cadences = self.cadences()

        # checking if empty
        if len(local_cadences) == 0:
            print("No cadences found in the piece")
            return None

        # filtering for sounding
        if sounding != None:
            local_cadences = local_cadences[local_cadences["Sounding"] == sounding]
            if len(local_cadences) == 0:
                print("No cadences with given number of voices Sounding found in the piece")
                return None

        # generating Combined Type (if combinedType)
        if combinedType:
            local_cadences["Combined_Type"] = local_cadences["Tone"] + "_" + local_cadences["CadType"]
            selected_type = "Combined_Type"
        else:
            selected_type = "Tone"

        # groupby: Selected Type
        grouped_combined = pd.DataFrame(local_cadences.groupby([selected_type]).size().reset_index(name='Count'))

        # displaying all values (if displayAll)
        if displayAll:
            if selected_type == "Tone":
                grouped_combined['Tone'] = pd.Categorical(grouped_combined.Tone, categories=order_array, ordered=True)
                grouped_combined = grouped_combined.sort_values(by='Tone')
            fig = px.line_polar(grouped_combined, r="Count", theta=selected_type, category_orders={"Tone": order_array}, line_close=True)
        else:
            fig = px.line_polar(grouped_combined, r="Count", theta=selected_type, line_close=True)

        # including the Title
        fig.update_layout(title_text=(self.metadata['composer'] + ": " + self.metadata['title']))
        if renderer == 'streamlit':
            return fig
        else:
            fig.show(renderer=renderer)

    # setting up the figure size:
    def _plot_default(self):

        """
        Set sns plot size for cadence progress tool.
        """
        if '_plot_default' not in self.analyses:
            sns.set_theme(rc={'figure.figsize':(15,9)})
            self.analyses['_plot_default'] = True


    def cadenceProgressPlot(self, includeType=False, cadTone=None, cadType=None, customOrder=None, includeLegend=True, renderer=""):

        '''
        Parameters Overview:

        * includeType: if set to True, the Cadence markers would be set based on both their Type. If set to False, a universal (round) marker will be used
        * cadTone: specify the Tone of cadences to explore. Takes an String input. Set to None by default
        * cadType: specify the Type of cadences to explore. Takes an String input. Set to None by default
        * customOrder: specify a custom order to be used for the plot (a dictionary: e.g. {"A":0, "B":1 ...}
        * includeLegend: flag to display legend; Default set to True

        Examples
        --------
        ```python
        cadenceProgressPlot(includeType=True)
        ```
        '''
        # runs sns plot layout
        self._plot_default()

        # defining markers for Cadence Types
        
        cadence_type_dict = {"Clausula Vera": "o", "Abandoned Clausula Vera": "v", "Evaded Clausula Vera": "^",
                     "Authentic" : "<", "Evaded Authentic": ">", "Abandoned Authentic": "8", "Double Leading Tone" : "s",
                     "Evaded Double Leading Tone": "p", "Abandoned Double Leading Tone": "P", "Phrygian Clausula Vera": "d",
                     "Altizans Only": "h", "Evaded Altizans Only": "H", "Leaping Contratenor": "X", "Reinterpreted": "D", 
                     "Phrygian": "d", "None": "*", "Quince": "."}

        # defining the default order list (or accepting the custom one)
        if customOrder == None:
            order_dict = {"Eb":0, "Bb":1, "F":2, "C":3, "G":4, "D":5, "A":6, "E":7, "B":8, "F#":9, "Db":10, "Ab":11}
        else:
            order_dict = customOrder

        # get cadences
        local_cadences = self.cadences()

        # check for a lookup type
        if cadType != None:
            local_cadences = local_cadences[local_cadences["CadType"] == cadType]

        # check for a lookup tone
        if cadTone != None:
            local_cadences = local_cadences[local_cadences["Tone"] == cadTone]

        # check if empty
        if len(local_cadences) < 1:
            print("No cadences found!")
            return None

        # convert Tone to a Numerical
        local_cadences["Numerical"] = local_cadences["Tone"].apply(lambda x: order_dict.get(x))

        # filtering for Types
        if includeType:
            local_cadences["CadType"] = local_cadences["CadType"].fillna("None")
            sns.scatterplot(x=local_cadences['Progress'], y=local_cadences['Numerical'], style=local_cadences["CadType"], markers=cadence_type_dict, s=140)
        else:
            sns.scatterplot(x=local_cadences['Progress'], y=local_cadences['Numerical'], s=140)

        # arranging Ticks and Tick labels
        plt.yticks(ticks=list(order_dict.values()), labels=list(order_dict.keys()))

        # producing the Type legend
        if includeType:
            type_patch_array = []
            for type_item in local_cadences["CadType"].unique().tolist():
                type_patch_array.append(mlines.Line2D([0], [0], marker=cadence_type_dict[type_item], color='black', label=type_item, markerfacecolor='black', markersize=10, linewidth=0))
                plt.legend(handles=type_patch_array)

        # Producing the chart legend
        if includeLegend:
            plt.title("Cadence Progress Graph: " + self.metadata["title"])
        plt.ylabel("Cadence Tone")
        if renderer == "streamlit":
            return plt
        else:
            plt.show()

    def markFourths(self):
        '''
        Distinguish between consonant and dissonant fourths. Returns a df of the diatonic,
        directed, and simple intervals of the piece with a "D" appended to dissonant fourths.
        Consonant fourths and all other intervals remain unchanged. A fourth is considered
        dissonant if it is against the same pitch class as the lowest sounding note.'''
        if 'AnalyzeFourths' in self.analyses:
            return self.analyses['AnalyzeFourths']
        if len(self._getPartNames()) == 1:
            self.analyses['AnalyzeFourths'] = pd.DataFrame()
            return self.analyses['AnalyzeFourths']
        har = self.harmonic('d', True, False).copy()
        nr = self.notes().ffill()
        lowLine = self.lowLine()
        label = 'D'  # the label to use for fourths against the lowest note
        for col in har.columns:
            for i in har.index:
                if har.at[i, col] == '4':
                    lowerVoice = col.split('_')[0]
                    lowerNote = nr.at[i, lowerVoice]
                    lowest = lowLine.asof(i)
                    if lowerNote[0] == lowest[0]:
                        har.at[i, col] += label
                elif har.at[i, col] == '-4':
                    upperVoice = col.split('_')[1]
                    upperNote = nr.at[i, upperVoice]
                    lowest = lowLine.asof(i)
                    if upperNote[0] == lowest[0]:
                        har.at[i, col] += label
        self.analyses['AnalyzeFourths'] = har
        return self.analyses['AnalyzeFourths']


    def supplementum(self):
        '''
        Return the portion of the piece that corresponds to the supplementum, or what is often called a Plagal Coda. 
        This is defined as part after the last [Authentic] cadence in the piece.'''
        if 'Supplementum' not in self.analyses:
            cads = self.cadences()
            if cads['Progress'].iat[-1] == 1:
                supp = None
            else:
                lastCad = cads.index[-1]
                supp = self.notes().loc[lastCad:]
            self.analyses['Supplementum'] = supp
        return self.analyses['Supplementum']

    def _alpha_only(self, value):
        """
        This helper function is used by HR classifier.  It removes non-alphanumberic characters from lyrics
        """
        if isinstance(value, str):
            return re.sub(r'[^a-zA-Z]', '', value)
        else:
            return value

    def homorhythm(self, ngram_length=4, full_hr=True):
        """
        This function predicts homorhythmic passages in a given piece.
        The method follows various stages:

        Gets durational ngrams, and finds passages in which these are the same in two or more voices at a given offsets;
        Gets syllables at every offset, and identifies passages where two or more voices are singing the same lyrics_hr;
        Checks the number of active voices (thus eliminating places where some voices have rests).

        Users can supply either of two arguments:

        'ngram_length' (which is 4 by default, and determines the number of durations and syllables that must be in common among the voices in order to be marked as HR);

        'full_hr' (which is True default).  When `full_hr=True` the method will find any passage where _all active voices_ share the same durational ngram and syllables; if `full_hr=False` the method will find any passage where even _two voices_ share the same durational ngram and the same syllables.

        Examples
        --------
        ```python
        piece.homorhythm()
        piece.homorhythm(ngram_length=4, full_hr=True)
        ```

        Also see verovioHomorhythm() for a function that prints results.


        """
        # active version with lyric ngs
        nr = self.notes()
        dur = self.durations(df=nr)

        # add ng = exclude=[] to arguments in ngrams
        # specify ngram length with arguments
        ng = self.ngrams(df=dur, n=ngram_length, exclude=[])
        dur_ngrams = []
        for index, rows in ng.iterrows():
            dur_ngrams_no_nan = [x for x in rows if pd.isnull(x) == False]
            dur_ngrams.append(dur_ngrams_no_nan)
        ng['dur_ngrams'] = dur_ngrams
        ng['active_voices'] = ng['dur_ngrams'].apply(len)
        ng['number_dur_ngrams'] = ng['dur_ngrams'].apply(lambda lyst: len(set(lyst)))

        # from JS to check full_hr or partial
        if full_hr == True:
            ng = ng[(ng['number_dur_ngrams'] < 2) & (ng['active_voices'] > 1)]
        else:
            ng = ng[ng['number_dur_ngrams'] < ng['active_voices']]

        #find involved voices

        hr_voices = []
        for index, rows in ng. iterrows():
            seen = set()
            hr_ngrams = []
            for x in rows['dur_ngrams']:
                if x in seen and not x in hr_ngrams:
                    hr_ngrams.append(x)
                else:
                    seen.add(x)
            hr_v = []
            for index, value in rows.items():
                if value in hr_ngrams:
                    hr_v.append(index)
            hr_voices.append(hr_v)

        ng['hr_voices'] = hr_voices

        # get the lyrics as ngrams to match the durations
        lyrics = self.lyrics()
        lyrics = lyrics.map(self._alpha_only)

        # specify ngram length with arguments
        lyrics_ng = self.ngrams(df=lyrics, n=ngram_length)

        # filter lyric ng's according to what we already know about durations:
        ng_list = ng.index.to_list()
        filtered_lyric_ngs = lyrics_ng.filter(items = ng_list, axis=0)

        # count the lyric_ngrams at each position
        syll_set = []
        for index, rows in filtered_lyric_ngs.iterrows():
            syll_no_nan = [z for z in rows if pd.isnull(z) == False]
            syll_set.append(syll_no_nan)
        filtered_lyric_ngs['syllable_set'] = syll_set
        filtered_lyric_ngs["count_lyr_ngrams"] = filtered_lyric_ngs["syllable_set"].apply(lambda lyst: len(set(lyst)))

        # and the number of active voices
        filtered_lyric_ngs['active_syll_voices'] = filtered_lyric_ngs['syllable_set'].apply(len)
        if full_hr == True:
            hr_sylls_mask = filtered_lyric_ngs[(filtered_lyric_ngs['active_syll_voices'] > 1) & (filtered_lyric_ngs['count_lyr_ngrams'] < 2)]
        else:
            hr_sylls_mask = filtered_lyric_ngs[filtered_lyric_ngs['active_syll_voices'] > filtered_lyric_ngs['count_lyr_ngrams']]

        # combine of both dur_ng and lyric_ng to show passages where more than 2 voices have the same syllables and durations
        ng = ng[['active_voices', 'number_dur_ngrams', 'hr_voices']]
        hr = pd.merge(ng, hr_sylls_mask, left_index=True, right_index=True)
        # the intersection of coordinated durations and coordinate lyrics
        hr['voice_match'] = hr['active_voices'] == hr['active_syll_voices']
        # retain ngram length for use with ema
        hr['ngram_length'] = int(ngram_length)
        result = self.detailIndex(hr, offset=True)
        result["Progress"] = (result.index.get_level_values(2) / self.notes().index[-1])

        if len(result) == 0:
            print ("No HR passages found in " + self.metadata['composer'] + ":" + self.metadata['title'])
        else:

        

            return result

    def _entryHelper(self, col, fermatas=True):
        """
        Return True for cells in column that correspond to notes that either
        begin a piece, or immediately preceded by a rest, double barline, or
        a fermata. For fermatas, this is included by default but can be
        switched off by passing False for the fermatas paramter.
        """
        barlines = self.barlines()[col.name]
        _fermatas = self.fermatas()[col.name].shift()
        _col = col.dropna()
        shifted = _col.shift().fillna('Rest')
        mask = ((_col != 'Rest') & ((shifted == 'Rest') | (barlines == 'double') | (_fermatas)))
        return mask

    def entryMask(self, fermatas=True):
        """
        Return a dataframe of `True`, `False`, or NaN values which can be used as
        a mask (filter). When applied to another dataframe, only the True cells
        in the mask will be kept.

        Examples
        --------
        ```python
        piece = importScore('path_to_piece')
        mask = piece.entryMask()
        df = piece.notes()
        df[mask].dropna(how='all')
        ```

        If fermatas is set to True (default), anything coming immediately after
        a fermata will also be counted as an entry.
        """
        key = ('EntryMask', fermatas)
        if key not in self.analyses:
            nr = self.notes()
            self.analyses[key] = nr.apply(self._entryHelper, args=(fermatas,))
        return self.analyses[key]

    @_records_settings('entries', ('n', 'thematic', 'anywhere'))
    def entries(self, df=None, n=None, thematic=False, anywhere=False, fermatas=True, exclude=['Rest']):
        """
        Return a filtered copy of the passed df that only keeps the events in
        that df if they either start a piece or come after a silence. If the df
        parameter is left as None, it will be replaced with melodic interval results
        calculated after combining unisons and using diatonic intervals without
        interval quality, and with end=False since this is needed specifically
        for this use case.

        When melodic intervals are calculated with `end=False` the offset of each
        melodic entry is the starting offset of the first note in the melody. If you
        want melodies 4 notes long, for example, note that this would be n=3,
        because four consecutive notes are constitute 3 melodic intervals.
        If the n parameter is not None, then the default melodic interval results
        or passed df argument will be replaced with n-long ngrams of those events.
        Note that this does not currently work for dataframes where the columns
        are combinations of voices, e.g. harmonic intervals.

        If `thematic` is set to `True`, this method returns all instances of entries
        that happen at least twice anywhere in the piece. This means
        that a melody must happen at least once coming from a rest, and at least
        one more time, though the additional time doesn't have to be after a rest.
        If `anywhere` is set to `True`, the final results returned include all
        instances of entry melodies, whether they come from rests or not.
        If `fermatas` is set to `True` (default), any melody starting immediately
        after a fermata will also be counted as an entry.
        `exclude` is passed to `ngrams()` when `n` is given. It defaults to
        `['Rest']` (the same as `ngrams()`), so entry n-grams never contain a
        rest. Pass `exclude=[]` to keep n-grams that contain rests. It has no
        effect when `n` is None.
        """
        if df is None:
            nr = self.notes(combineUnisons=True)
            df = self.melodic(df=nr, kind='d', end=False)
        if n is not None:
            df = self.ngrams(df, n, exclude=exclude)
        mask = self.entryMask(fermatas)
        num_parts = len(mask.columns)
        mask.columns = df.columns[:num_parts]
        entries = df.copy()
        entries.iloc[:, :num_parts] = entries.iloc[:, :num_parts][mask]
        source = entries.copy()
        if anywhere:
            ret = df[df.isin(entries.stack().values)].copy()
        else:
            ret = entries.copy()
        if thematic:
            stack = ret.iloc[:, :num_parts].stack()
            counts = stack.value_counts()
            recurring = counts[counts > 1].index
            # recurring_entries = recurring[recurring.isin(ret.stack())]
            ret = ret[ret.isin(recurring)]
        ret.dropna(how='all', subset=ret.columns[:num_parts], inplace=True)
        return ret

    def _find_entry_int_distance(self, coordinates):
        """
        This helper function is used as part of presentationTypes.

        This function finds the melodic intervals between the first notes of
        successive entries in a given presentation type.

        They are represented as intervals with quality and direction,
        thus P-4, m3, P5, P5, M-9, P-4, P4
        """
        all_tones = self._getM21Objs()
        notes = [all_tones.at[item] for item in coordinates]
        entry_ints = [_directed_name_from_note_strings(notes[i], notes[i + 1]) for i in range(len(notes) - 1)]
        return entry_ints

    def _split_by_threshold(seq, max_diff=70):
        """
        This helper function is used as part of presentationTypes.
        This function finds gaps between sequences of matching melodic entries.
        The threshold is set to 70 offsets by default--under about 10 measures.
        """
        it = iter(seq)
        last = next(it)
        part = [last]

        for curr in it:
            if curr - last > max_diff:
                yield part
                part = []

            part.append(curr)
            last = curr

        yield part

    # July 2022 added to check for overlap
    def _dur_ngram_helper(df, ng_durs):
        """
        This helper is used by the presentation type classifier to check
        total duration of each ngram in a given set of soggetti for a
        presentation type.

        Note that it relies on the ng_dur dataframe that appears in the
        presentation type classifier itself:

        ```python
        ng_durs = self.durations(df=entries)
        ```

        These in turn are saved as a string to check for overlaps among entries.
        """
        dur_list = []
        l = list(zip(df["Offsets"], df["Voices"]))
        for pair in l:
            dur_of_ng = ng_durs.loc[pair[0], pair[1]]
            dur_list.append(dur_of_ng)
        return dur_list

    # July 2022 added to check for overlap
    def _entry_overlap_helper(_dict):
        """
        This private function is used as part of the last stage of the Presentation
        Type classifier.  It reports the overlap (in offsets) between successive entries
        in a given point of imitation.
        """
        return [_dict["Entry_Durs"][i] + _dict["Offsets"][i] - _dict["Offsets"][i+1]
                for i in range(len(_dict["Entry_Durs"]) - 1)]

    # July 2022 added to check for overlap
    def _non_overlap_count(list_overlaps):
        """
        This private function calculates the number of non-overlapping entries
        in a given point of imitation.  It is used by the Presentation Type
        classifier.
        """
        res = sum(i < 1 for i in list_overlaps)
        return res

    def _classify_by_offset(offset_diffs):
        """
        This helper function is used as part of presentationTypes.
        This function predicts the Presentation Types. It relies of the differences between
        the first offsets of successive melodic entries.

        * If the offset differences are identical:  PEN
        * If the odd-numbered offset differences are identical:  ID, since these represent
        situations in which the entries 1-2 have the same offset difference as entries 3-4
        * If the offset differences are all different:  FUGA
        """
        alt_list = offset_diffs[::2]

        if len(set(offset_diffs)) == 1 and len(offset_diffs) > 1:
            return 'PEN'
        # elif (len(offset_difference_list) %2 != 0) and (len(set(alt_list)) == 1):
        elif (len(offset_diffs) % 2 != 0) and (len(set(alt_list)) == 1) and (len(offset_diffs) >= 3):
            return 'ID'
        elif len(offset_diffs) >= 1:
            return 'FUGA'

    # July 2022:  This Replaces the Previous helper
    def _temp_dict_of_details(self, df, det, matches):
        """
        This helper function is used as part of presentationTypes.
        It assembles various features for the presentation types
        into a single temporary dictionary, which in turn is appended to the dataframe of 'points'

        Here we also check for parallel entries in various combinations, then remove
        the parallel entry based on preferred intervals of imitation (normally P1, P4, P5, P8), considered
        in relation to the previous (or following) non-parallel voice.

        The other parallel entry is marked and noted in a separate field.

        """
        # array = df[df.index.get_level_values(0).isin(slist)]
        short_offset_list = df['index'].to_list()
        voice_list = df['voice'].to_list()

        # check length vs set to know whether there are repeating offsets
        if len(short_offset_list) > 2 and len(short_offset_list) > len(set(short_offset_list)):
            # print(short_offset_list)
            parallel_entries = True
            # if yes, then get the offsets that repeat
            repeating_offsets = ([offset for offset, count in collections.Counter(short_offset_list).items() if count > 1])
            # find the index position of each repeating offset
            # then look ahead and back to get the next voice and the 'referring' entry
            # check that the duplicate is not the first entry!
            # if the dups are in the first position, check to make sure they are not the last too!
            # this is the last pair, then we leave, as this is not even a three-voice pattern
            for repeated_offset in repeating_offsets:
                # print(reptead)
                first_dup_index = short_offset_list.index(repeated_offset)
                second_dup_index = first_dup_index + 1

                # assuming more than two voices, then resume testing
                if first_dup_index == 0 and second_dup_index != len(short_offset_list)-1:
                    # next voice details:
                    next_real_entry_index = first_dup_index + 2
                    next_real_entry_offset = short_offset_list[next_real_entry_index]
                    next_real_entry_voice = voice_list[next_real_entry_index]
                    # first voice details
                    first_dup_voice = voice_list[first_dup_index]
                    first_dup_voices_list = [first_dup_voice, next_real_entry_voice]
                    # first pair coordinates
                    first_dup_offset_list = [repeated_offset, next_real_entry_offset]
                    first_dup_tone_coordinates =  list(zip(first_dup_offset_list, first_dup_voices_list))
                    # second voice details and coordinates
                    second_dup_voice = voice_list[second_dup_index]
                    second_dup_voices_list = [second_dup_voice, next_real_entry_voice]
                    second_dup_offset_list = [repeated_offset, next_real_entry_offset]
                    second_dup_tone_coordinates = list(zip(second_dup_offset_list, second_dup_voices_list))
                    # get the intervals
                    first_mel_ints = self._find_entry_int_distance(first_dup_tone_coordinates)
                    second_mel_ints = self._find_entry_int_distance(second_dup_tone_coordinates)
                    #  print("First Pair: ", first_mel_ints, "Second Pair:", second_mel_ints)

                # As long as the dups are not in the first position in the list:
                if first_dup_index != 0:
                    prior_entry_index = first_dup_index - 1
                    # prior voice details
                    prior_voice_offset = short_offset_list[prior_entry_index]
                    prior_entry_voice = voice_list[prior_entry_index]
                    # first voice details
                    first_dup_voice = voice_list[first_dup_index]
                    first_dup_voices_list = [prior_entry_voice, first_dup_voice]
                    # first pair coordinates
                    first_dup_offset_list = [prior_voice_offset, repeated_offset]
                    first_dup_tone_coordinates =  list(zip(first_dup_offset_list, first_dup_voices_list))
                    # second voice details and coordinates
                    second_dup_voice = voice_list[second_dup_index]
                    second_dup_voices_list = [prior_entry_voice, second_dup_voice]
                    second_dup_offset_list = [prior_voice_offset, repeated_offset]
                    second_dup_tone_coordinates = list(zip(second_dup_offset_list, second_dup_voices_list))
                    # get the intervals
                    first_mel_ints = self._find_entry_int_distance(first_dup_tone_coordinates)
                    second_mel_ints = self._find_entry_int_distance(second_dup_tone_coordinates)
                    # print("First Pair: ", first_mel_ints, "Second Pair:", second_mel_ints)

                # list of preferred intervals for selecting entry (the other will become 'parallel')
                preferred_list = ["P1", "P4", "P-4", "P5", "P-5", "P8", "P-8", "P12", "P-12"]
                # if both entries are preferred intervals, take the first (top) one
                if first_mel_ints[0] and second_mel_ints[0] in preferred_list:
                    #  print("First Pair")
                    del short_offset_list[second_dup_index]
                    time_intervals = np.diff(short_offset_list).tolist()
                    parallel_voice = voice_list[second_dup_index]
                    del voice_list[second_dup_index]
                    tone_coordinates = list(zip(short_offset_list, voice_list))
                    melodic_intervals = self._find_entry_int_distance(tone_coordinates)

                # if the first is preferred, take it
                elif first_mel_ints[0] in preferred_list:
                    # print("First Pair")
                    del short_offset_list[second_dup_index]
                    time_intervals = np.diff(short_offset_list).tolist()
                    parallel_voice = voice_list[second_dup_index]
                    del voice_list[second_dup_index]
                    tone_coordinates = list(zip(short_offset_list, voice_list))
                    melodic_intervals = self._find_entry_int_distance(tone_coordinates)

                # if the second is preferred, take it
                elif second_mel_ints[0] in preferred_list:
                    del short_offset_list[first_dup_index]
                    time_intervals = np.diff(short_offset_list).tolist()
                    parallel_voice = voice_list[first_dup_index]
                    del voice_list[first_dup_index]
                    tone_coordinates = list(zip(short_offset_list, voice_list))
                    melodic_intervals = self._find_entry_int_distance(tone_coordinates)
                    #  print("Second Pair")

                # if neither is preferred, take the first
                else:
                    del short_offset_list[second_dup_index]
                    time_intervals = np.diff(short_offset_list).tolist()
                    parallel_voice = voice_list[second_dup_index]
                    del voice_list[second_dup_index]
                    tone_coordinates = list(zip(short_offset_list, voice_list))
                    melodic_intervals = self._find_entry_int_distance(tone_coordinates)
        # if there are no parallel entries, simply find the time intervals and melodic intervals
        # between entries
        else:
            parallel_entries = False
            parallel_voice = None
            # array = df[df.index.get_level_values(0).isin(slist)]
            short_offset_list = df['index'].to_list()
            time_intervals = np.diff(df['index']).tolist()
            voice_list = df['voice'].to_list()
            tone_coordinates =  list(zip(short_offset_list, voice_list))
            melodic_intervals = self._find_entry_int_distance(tone_coordinates)

        meas_beat = det[det.index.get_level_values('Offset').isin(short_offset_list)]
        mb2 = meas_beat.reset_index()
        mb2['mb'] = mb2["Measure"].astype(str) + "/" + mb2["Beat"].astype(str)
        meas_beat_list = mb2['mb'].to_list()

        # temp results for this set
        temp = {"Composer": self.metadata["composer"],
                "Title": self.metadata["title"],
                'First_Offset': short_offset_list[0],
                'Offsets': short_offset_list,
                'Measures_Beats': meas_beat_list,
                "Soggetti": matches,
                'Voices': voice_list,
                'Time_Entry_Intervals': time_intervals,
                'Melodic_Entry_Intervals': melodic_intervals,
                "Parallel_Entries": parallel_entries,
                "Parallel_Voice": parallel_voice}
        return temp
    
    def _offset_joiner(self, a):

        '''
        This private function is used to turn the offset diffs and melodic entry intervals and melodies into strings for the network
        '''
        return tuple_to_string(a, separator='_')
    
    def _split_dataframe(self, df, column, threshold):

        '''
        This private helper function is used with the results of p types in ordeer to identify NIMs.
        '''
        # Sort the DataFrame based on the given column
        df = df.reset_index()
        # Calculate the absolute difference between consecutive values in the column
        diff = df[column].diff().abs()
        # Create a boolean mask where the absolute difference exceeds the threshold
        mask = diff > threshold
        # Identify the indices where the mask is True
        split_indices = mask[mask == True].index
        # Split the DataFrame into multiple frames based on the identified indices
        frames = []
        start_idx = 0
        for idx in split_indices:
            frames.append(df[start_idx:idx])
            start_idx = idx 
        # Include the remaining portion of the DataFrame as the final frame
        frames.append(df[start_idx:])
        final_frames = []
        for frame in frames:
            if len(frame) > 1:
                final_frames.append(frame)
        
        return final_frames
    
    def _parallel_voice_check(self, this_row_parallel_voice, next_row_parallel_voice):
        '''
        This private function is used with to help find NIMs as part of the final dictionary of temporary values.
        It checks whether there are "None" values in any of the p type results used to process the fugas.
        '''
        if this_row_parallel_voice is not None and next_row_parallel_voice is not None:
            parallel_voice = this_row_parallel_voice + next_row_parallel_voice
        elif this_row_parallel_voice is not None:
            parallel_voice = this_row_parallel_voice
        elif next_row_parallel_voice is not None:
            parallel_voice = next_row_parallel_voice
        else:
            parallel_voice = None
        return parallel_voice

    @_records_settings('presentationTypes',
                       ('kind', 'end', 'melodic_ngram_length', 'limit_to_entries', 'body_flex',
                        'head_flex', 'include_hidden_types', 'combine_unisons'), inherit=())
    def presentationTypes(self, kind='d', end=False, melodic_ngram_length=4, limit_to_entries=True,
                          body_flex=0, head_flex=1, include_hidden_types=False,
                          combine_unisons=False):
        """
        This function uses several other functions to classify the entries in a given piece.
        The output is a list, in order of offset, of each presentation type, including information about
        
        * measures/beats (of each entry)
        * starting offset (of each entry)
        * soggetti involved (depending on 'flex' settings, there could be more tha one)
        * melodic intervals of entry (the melodic distance between the first tones of successive entries)
        * time intervals of entry (the duration in offets from one entry to the next)
        * presense of flexed entries (either head or body of soggetto, depending on the settings)
        * presense of parallel entries (the parallel entry is reported separately, and is not included in the
        metadata about Time or Melodic intervals of imitation; the preferred intervals are
        ["P1", "P4", "P-4", "P5", "P-5", "P8", "P-8", "P12", "P-12"] and can be adjusted via the code
        for _temp_dict_of_details
        * how many of the entries fail to overlap with another one

        It is also possible to find PEns and IDs that are 'hidden' within
        longer Fugas. Note that this method finds both PEns and IDs that can be
        found among all combinations of voices in a longer fuga (thus between
        entries 1, 2, 4; 2, 4, 5, etc) as well as thosefound between successive entries.

        Arguments include:

        * set ngram length with 'melodic_ngram_length' (=4 by default)
        * limit_to_entries (True by default) finds only soggetti that start after a rest or after a section break.
        * setting this to "False" will produce a 'moving window' of all sub-strings (and Presentation Types) created by the
        soggetto, starting on notes 1, 2, 3, 4, etc.
        * set 'combineUnisons' as True or False (False by default)set the length of the soggetti with `melodic_ngram_length`
        * set the maximum difference between the first interval in similar soggetto with 'head_flex' (=1 by default)
        * set the maximum difference between similar soggetti with `body_flex` (=0 by default)
        * for chromatic vs diatonic, compound, and directed data in soggetti, see `interval_settings`
        * to include all the hidden PENs and IDS (those found within longer Fugas),
        use `include_hidden_types == True` (set to False by default)
        * for faster (and simpler) listing of points of imitation without hidden forms, use `include_hidden_types == False` (= default)


        Examples
        --------
        ```python
        piece = importScore('url')
        piece.presentationTypes(head_flex=1)
        ```

        Note that the output of this function can be used with verovioPtypes to show
        each cadence in staff notation.
        """
        memo_key = ('PresentationTypes', kind, end, melodic_ngram_length, limit_to_entries,
            body_flex, head_flex, include_hidden_types, combine_unisons)
        if memo_key in self.analyses:
            return self.analyses[memo_key]
        nr = self.notes(combineUnisons=combine_unisons)
        mel = self.melodic(df=nr, kind=kind, end=end)
        mel_ng = self.ngrams(df=mel, exclude=['Rest'], n=melodic_ngram_length)
        if limit_to_entries:
            entries = self.entries(mel_ng)
        else:
            entries = self.ngrams(df=mel, exclude=['Rest'], n=melodic_ngram_length)
        # remove entries that start at fractional offsets
        integer_mask = entries.index % 1 == 0
        entries = entries[integer_mask]
        # get ngram durs to use for overlap check as part of _temp files
        ng_durs = self.durations(df=entries)
        points = pd.DataFrame(columns=['Composer',
                    'Title',
                    'Presentation_Type',
                    'First_Offset',
                    'Measures_Beats',
                    'Melodic_Entry_Intervals',
                    'Offsets',
                    'Soggetti',
                    'Time_Entry_Intervals',
                    'Voices'])
        points2 = pd.DataFrame()
        # defines column order in final df
        # others are at the end for the overlapping entries
        col_order = list(points.columns) + ['Number_Entries',
                                            'Flexed_Entries',
                                            'Parallel_Entries',
                                            'Parallel_Voice',
                                            'Count_Offsets',
                                            'Offsets_Key']

        det = self.detailIndex(nr, offset=True, progress=True)
        # ngrams of melodic entries
        mels_stacked = entries.stack().to_frame()
        mels_stacked.rename(columns =  {0:"pattern"}, inplace = True)
        # edit distance, based on side-by-side comparison of melodic ngrams
        # gets flexed and other similar soggetti
        dist = self.flexed_distance(head_flex, entries)
        dist_stack = dist.stack().to_frame()
        # # filter distances to threshold.  <2 is good
        distance_factor = body_flex + 1
        filtered_dist_stack = dist_stack[dist_stack[0] < distance_factor]
        filtered_dist = filtered_dist_stack.reset_index()
        filtered_dist.rename(columns =  {'level_0':"source", 'level_1':'match'}, inplace = True)
        # # Group the filtered distanced patterns
        full_list_of_matches = filtered_dist.groupby('source')['match'].apply(list).reset_index()

        list_temps = []
        # # classification without hidden types
        if include_hidden_types == False:
            for matches in full_list_of_matches["match"]:
                related_entry_list = mels_stacked[mels_stacked['pattern'].isin(matches)]
                entry_array = related_entry_list.reset_index(level=1).rename(columns = {'level_1': "voice", 0: "pattern"})
                dfs = self._split_dataframe(entry_array, "index", 70)
                # classification of the full set
                for df in dfs:
                    temp = self._temp_dict_of_details(df, det, matches)
                    # print(temp)
                    if temp in list_temps:
                        pass
                    else:
                        list_temps.append(temp)
            points = pd.DataFrame(list_temps)
            if not points.empty:
                points["Count_Offsets"] = points["Offsets"].apply(lambda lyst: len(set(lyst)))
                points = points[points["Count_Offsets"] > 1]
                points["Count_Voices"] = points["Voices"].apply(lambda lyst: len(set(lyst)))
                points = points[points["Count_Voices"] > 1]
                points['Presentation_Type'] = points['Time_Entry_Intervals'].apply(ImportedPiece._classify_by_offset)
                points["Offsets_Key"] = points["Offsets"].apply(self._offset_joiner)
                points['Flexed_Entries'] = points["Soggetti"].apply(len) > 1
                points["Number_Entries"] = points["Offsets"].apply(len)
                if len(points) == 0:
                    print("No Presentation Types Found in " + self.metadata['composer'] + ":" + self.metadata['title'])
                else:
                    points = points.reindex(columns=col_order).sort_values("First_Offset")
                    # applying various private functions for overlapping entry tests.
                    # note that ng_durs must be passed to the first of these, via args
                    points["Entry_Durs"] = points[["Offsets", "Voices"]].apply(ImportedPiece._dur_ngram_helper, args=(ng_durs,), axis=1)
                    points["Overlaps"] = points[["Entry_Durs", "Offsets"]].apply(ImportedPiece._entry_overlap_helper, axis=1)
                    points["Count_Non_Overlaps"] = points["Overlaps"].apply(ImportedPiece._non_overlap_count)
                    points.drop(['Count_Offsets', 'Offsets_Key', 'Entry_Durs', 'Overlaps'], axis=1, inplace=True)
                    points["Progress"] = (points["First_Offset"] / self.notes().index[-1])        
                    points = points.sort_values("Progress")
                    points = points.reset_index(drop=True)
                    self.analyses[memo_key] = points
                    return points

        # classification with hidden types
        elif include_hidden_types == True:
            # hidden_types_list = ["PEN", "ID"]
            for matches in full_list_of_matches["match"]:
                related_entry_list = mels_stacked[mels_stacked['pattern'].isin(matches)]
                entry_array = related_entry_list.reset_index(level=1).rename(columns = {'level_1': "voice", 0: "pattern"})

                split_list = list(ImportedPiece._split_by_threshold(entry_array.index))
                for item in split_list:
                    # the initial classification of the full set
                    df = entry_array.loc[item].reset_index()
                    if len(df) > 1:
                    # df = df.reset_index()
                        temp = self._temp_dict_of_details(df, det, matches)
                        list_temps.append(temp)

                    if len(item) > 2 :
                        # make range from 2 to allow for fugas needed in NIMs
                        for r in range(3, 6):
                            list_combinations = list(combinations(item, r))
                            for slist in list_combinations:
                                df = entry_array.loc(axis=0)[slist].reset_index()
                                temp = self._temp_dict_of_details(df, det, matches)
                                list_temps.append(temp)
            # 8/24 patch for empty lists
            if len(list_temps) == 0:
                print("No Hidden Types Found in " + self.metadata['composer'] + ":" + self.metadata['title'])
            else:
                points = pd.DataFrame(list_temps)
                if not points.empty:
                    points["Count_Offsets"] = points["Offsets"].apply(lambda lyst: len(set(lyst)))
                    points = points[points["Count_Offsets"] > 1]
                    points = points[points["Voices"].apply(lambda lyst: len(set(lyst))) > 1]
                    points['Presentation_Type'] = points['Time_Entry_Intervals'].apply(ImportedPiece._classify_by_offset)
                    points["Offsets_Key"] = points["Offsets"].apply(self._offset_joiner)
                    points['Flexed_Entries'] = points["Soggetti"].apply(len) > 1
                    points["Number_Entries"] = points["Offsets"].apply(len)
                    # return points
                    if len(points) == 0:
                        print("No Presentation Types Found in " + self.metadata['composer'] + ":" + self.metadata['title'])
                    else:
                        points = points.reindex(columns=col_order).sort_values("First_Offset")
                        points.drop_duplicates(subset=["Offsets_Key"], keep='first', inplace=True)
                        # applying various private functions for overlapping entry tests.
                        # note that ng_durs must be passed to the first of these, via args
                        points["Entry_Durs"] = points[["Offsets", "Voices"]].apply(ImportedPiece._dur_ngram_helper, args=(ng_durs,), axis=1)
                        points["Overlaps"] = points[["Entry_Durs", "Offsets"]].apply(ImportedPiece._entry_overlap_helper, axis=1)
                        # points["Count_Non_Overlaps"] = points["Overlaps"].apply(ImportedPiece._non_overlap_count)
                        points.drop(['Count_Offsets', 'Offsets_Key', 'Entry_Durs', 'Overlaps'], axis=1, inplace=True)
                        points["Progress"] = (points["First_Offset"] / self.notes().index[-1])
                        # return points
                        points = points.sort_values("Progress")
                        points = points.reset_index(drop=True)
                        self.analyses[memo_key] = points
                        return points
            
    # ------------------------------------------------ Verovio rendering helpers
    # Used by the verovio* print methods below. music21's MEI reader keeps each
    # note's xml:id as note.id, and Verovio keeps those ids on the SVG elements it
    # draws, so ids taken from the piece's music21 objects match the rendered
    # score and can be coloured. This works for MEI files only: Verovio gives
    # MusicXML notes ids of its own, so MusicXML excerpts render unhighlighted.

    def _getMEIString(self):
        """Return the text of the piece's score file (fetched once, then cached)."""
        if 'MEIString' not in self.analyses:
            # importScore normally stores the text already; this is the fallback
            if self.path.startswith('http'):
                text = _decode_score_bytes(httpx.get(self.path).content, self.path)
            elif os.path.isfile(self.path):
                with open(self.path, 'rb') as f:
                    text = _decode_score_bytes(f.read(), self.path)
            else:   # the path is the score itself (e.g. a file uploaded to the app)
                text = self.path.lstrip('﻿')
            self.analyses['MEIString'] = text
        return self.analyses['MEIString']

    def _verovioToolkit(self, page_width=3000, scale=30):
        """Return a Verovio toolkit with the piece loaded and the print methods' layout."""
        tk = verovio.toolkit()
        tk.loadData(self._getMEIString())
        tk.setScale(scale)
        tk.setOptions({"adjustPageHeight": True,  # Automatic page height
                       "pageWidth": page_width    # Width in pixels
                       })
        return tk

    def _measureRange(self, start, stop):
        """
        Verovio measureRange for measures start-stop, clamped to the measures in
        the score. If either end names a measure that doesn't exist (e.g. one
        past the final bar), Verovio ignores the selection and renders the whole
        piece, so each end is snapped inward to the nearest existing measure.
        """
        if 'measureNumbers' not in self.analyses:
            # MEI <measure n="..">, MusicXML <measure number="..">
            found = re.findall(r'<measure\b[^>]*?\s(?:n|number)="(\d+)"', self._getMEIString())
            self.analyses['measureNumbers'] = sorted({int(n) for n in found})
        nums = self.analyses['measureNumbers']
        start, stop = max(1, int(start)), int(stop)
        if not nums:
            return f"{start}-{stop}"
        lo = next((n for n in nums if n >= start), nums[-1])
        hi = next((n for n in reversed(nums) if n <= stop), nums[0])
        return f"{min(lo, hi)}-{max(lo, hi)}"

    def _verovioPages(self, tk, start, stop, highlight_ids=(), color=HIGHLIGHT_COLOR):
        """
        Render measures start-stop with the toolkit from _verovioToolkit and
        return (svg_pages, found), where `found` counts how many of
        `highlight_ids` appear in the rendering (0 for MusicXML sources).
        """
        tk.select({'measureRange': self._measureRange(start, stop)})
        tk.redoLayout()
        pages = [tk.renderToSVG(p) for p in range(1, tk.getPageCount() + 1)]
        ids = list(dict.fromkeys(highlight_ids or ()))
        found = sum(1 for i in ids if any(f'id="{i}"' in svg for svg in pages))
        if found:
            pages = [self._highlightSVG(svg, ids, color) for svg in pages]
        return pages, found

    @staticmethod
    def _highlightSVG(svg, ids, color=HIGHLIGHT_COLOR):
        """
        Return the SVG with a <style> block that colours the elements with the
        given ids. The rule is scoped to this SVG (by a unique attribute on its
        <svg> tag) because a notebook applies an output's styles to the whole
        page, and the same note ids appear in every excerpt of the piece.
        """
        m = re.search(r'<svg\b[^>]*>', svg) if ids else None
        if m is None:
            return svg
        scope = uuid.uuid4().hex[:12]
        root = f'svg[data-crim-highlight="{scope}"]'
        sel = ', '.join(f'{root} [id="{i}"], {root} [id="{i}"] *' for i in ids)
        # CDATA keeps the quotes intact when IPython's SVG() re-serializes the markup
        css = (f'<style><![CDATA[{sel} {{ fill: {color} !important; '
               f'color: {color} !important; }}]]></style>')
        tag = m.group(0)[:-1] + f' data-crim-highlight="{scope}">'
        return svg[:m.start()] + tag + css + svg[m.end():]

    @staticmethod
    def _reportHighlights(requested, found):
        """Explain why nothing was coloured when highlights were asked for."""
        if requested and not found:
            print("Note: no notes could be highlighted. Highlights need an MEI source "
                  "(Verovio assigns its own ids to MusicXML notes).")

    def _voiceName(self, voice):
        """Accept a part name ('Altus') or a staff number ('2', as numberParts gives)."""
        names = self._getPartNames()
        if voice in names:
            return voice
        by_number = {num: name for name, num in self._getPartNumberDict().items()}
        return by_number.get(str(voice))

    def _noteIdsAtOffset(self, offset, voices=None):
        """
        Return the xml:ids of the notes sounding (attacked or held) at `offset`.
        `voices` are part names or staff numbers to include (default: every voice).
        """
        objs = self._getM21Objs()
        if voices is None:
            cols = list(objs.columns)
        else:
            cols = [v for v in (self._voiceName(x) for x in voices) if v in objs.columns]
        ids = []
        for col in cols:
            s = objs[col].dropna()
            s = s[s.index <= offset]
            if s.empty:
                continue
            n, start = s.iloc[-1], s.index[-1]
            if not getattr(n, 'isNote', False):
                continue                  # a rest: nothing to colour
            if start + n.quarterLength <= offset:
                continue                  # the note ended before the offset
            if isinstance(n.id, str):     # a real xml:id, not a music21 memory id
                ids.append(n.id)
        return ids

    def _noteIdsInSpan(self, voice, offset, n_notes, combine_unisons=False, before=0):
        """
        Return (ids, (first_measure, last_measure)) for `n_notes` consecutive
        notes in `voice`, or ([], None) if there are none.

        The span starts at the first note at or after `offset`, moved back by
        `before` notes (e.g. 1 for melodic intervals made with end=True, whose
        offsets are those of each interval's second note). Notes are counted as
        crim_intervals counts them (so an n-gram of n intervals spans n + 1
        notes); with combine_unisons, repeated pitches count once but every MEI
        note in them is returned, as are tied continuations.
        """
        voice = self._voiceName(voice)
        if voice is None or n_notes < 1:
            return [], None
        events = self.notes(combineUnisons=combine_unisons)[voice].dropna()
        sounding = events[events != 'Rest']
        first = int(sounding.index.searchsorted(offset)) - int(before)
        if first < 0 or first >= len(sounding):
            return [], None
        start = sounding.index[first]
        last = sounding.index[min(first + n_notes, len(sounding)) - 1]
        later = events.index[events.index > last]
        end = later[0] if len(later) else self.score.highestTime
        objs = self._getM21Objs()[voice].dropna()
        span = [o for o in objs[(objs.index >= start) & (objs.index < end)]
                if getattr(o, 'isNote', False)]
        ids = [o.id for o in span if isinstance(o.id, str)]
        measures = [o.measureNumber for o in span if o.measureNumber is not None]
        return ids, ((min(measures), max(measures)) if measures else None)

    @staticmethod
    def _mergeSpans(spans):
        """Combine [(ids, (m1, m2)), ...] into (all_ids, (first, last)) for one excerpt."""
        ids = [i for span_ids, _ in spans for i in span_ids]
        ranges = [r for _, r in spans if r]
        if not ranges:
            return ids, None
        return ids, (min(r[0] for r in ranges), max(r[1] for r in ranges))

    def _offsetAt(self, measure, beat):
        """Offset of the first event at (measure, beat), for results indexed only by Measure/Beat."""
        key = 'MeasureBeatOffsets'
        if key not in self.analyses:
            idx = self.detailIndex(self.notes(), measure=True, beat=True, offset=True).index
            lookup = {}
            for m, b, o in zip(idx.get_level_values('Measure'), idx.get_level_values('Beat'),
                               idx.get_level_values('Offset')):
                lookup.setdefault((float(m), round(float(b), 4)), o)
            self.analyses[key] = lookup
        return self.analyses[key].get((float(measure), round(float(beat), 4)))

    def _measureAtOffset(self, offset):
        """Number of the measure sounding at `offset` (in any voice), or None."""
        objs = self._getM21Objs()
        objs = objs[objs.index <= offset]
        for col in objs.columns:
            s = objs[col].dropna()
            if len(s) and s.iloc[-1].measureNumber is not None:
                return s.iloc[-1].measureNumber
        return None

    def _rowOffsets(self, df):
        """
        Return the offset of each row of a result: from an 'Offset' (or, for
        ngrams(offsets='both'), 'First') index level, from Measure/Beat levels,
        or from a plain offset index.
        """
        idx = df.index
        names = list(idx.names)
        if 'Offset' in names:
            return list(idx.get_level_values('Offset'))
        if 'First' in names:
            return list(idx.get_level_values('First'))
        if 'Measure' in names and 'Beat' in names:
            return [self._offsetAt(m, b) for m, b in
                    zip(idx.get_level_values('Measure'), idx.get_level_values('Beat'))]
        if idx.nlevels == 1 and pd.api.types.is_numeric_dtype(idx):
            return list(idx)
        raise ValueError("Can't find offsets for these rows: the index needs an 'Offset' "
                         "level, Measure and Beat levels, or plain offsets.")

    # new print methods with verovio
    def verovioCadences(self, df=None, highlights=False, highlight_color=HIGHLIGHT_COLOR):
        """
        This function is used to display the results of the Cadence
        classifier in the Notebook with Verovio (learn more at:  https://www.verovio.org/index.xhtml).  Each excerpt is
        three measures long:  the measure of the final tone of the cadence
        and the measures before and after it (only two for a cadence in the
        final bar).

        The function also displays metadata about each excerpt, drawn from the
        cadence results dataframe:  piece ID, composer, title, measures, type of
        cadence, beat of the bar in which the final tone is heard, and evaded
        status.

        Parameters
        ----------
        df : pandas.DataFrame, optional
            The (optionally filtered) result of `piece.cadences()`. None
            (default) runs `piece.cadences()`.
        highlights : bool, optional (default False)
            If True, colour the arrival notes of each cadence: the notes
            sounding at the cadence's Offset in the voices that take part in it
            (its cadential voice functions). Requires an MEI source.
        highlight_color : str, optional
            CSS colour for the highlighted notes (default red, '#d62728').

        Examples
        --------
        You will need to run cadences = piece.cadences() in order to build the
        initial set of results, then pass these results to the Verovio print function:

        ```python
        cadences = piece.cadences()
        piece.verovioCadences(cadences)
        ```

        It is also possible to pass a filtered list of cadences to this function
        by specifying a df into `verovioCadences`()` as shown below:

        ```python
        cadences = piece.cadences()
        cadences_filtered = cadences[cadences['Tone'] == 'G']
        piece.verovioCadences(cadences_filtered)
        ```

        To show the arrival notes of each cadence in red:

        ```python
        piece.verovioCadences(cadences_filtered, highlights=True)
        ```
        """
        tk = self._verovioToolkit()
        # adding option to import filtered df of cadences
        if df is None:
            cadences = self.cadences()
        else:
            cadences = df
        part_maps = {}
        if highlights and 'PartMap' not in cadences.columns:
            # voice_detail adds the PartMap (CVF -> staff numbers); cadences() is memoized
            full = self.cadences(voice_detail=True)
            part_maps = dict(zip(full['Offset'], full['PartMap']))
        found_any = 0
        for cad, row in cadences.iterrows():
            c_meas = row["Measure"]
            c_tone = row["Tone"]
            c_type = row["CadType"]
            c_beat = row["Beat"]
            cvfs = row['CVFs']
            low = int(c_meas-1)
            high = int(c_meas+1)   # clamped to the final bar in _verovioPages
            ids = []
            if highlights:
                offset = row['Offset'] if 'Offset' in row.index else self._offsetAt(c_meas, c_beat)
                part_map = row['PartMap'] if 'PartMap' in row.index else part_maps.get(offset)
                if offset is not None:
                    voices = [num for nums in part_map.values() for num in nums] if part_map else None
                    ids = self._noteIdsAtOffset(offset, voices)

            # select verovio measures, redo layout and render
            pages, found = self._verovioPages(tk, low, high, ids, highlight_color)
            found_any += found

            # get the number of pages and display the music
            print("Results:")
            for music in pages:
                print("File Name: ", self.file_name)
                print(self.metadata['composer'])
                print(self.metadata['title'])
                print("Cadence End Measure:", c_meas)
                print("Beat: ", c_beat)
                print("Cadence Tone: ", c_tone)
                print("Cadence Type: ", c_type)
                print("Cadential Voice Functions: ", cvfs)
                display(HTML(music))
        self._reportHighlights(highlights and len(cadences), found_any)
    # January 2023 addition to print score or excerpt

    def verovioPrintExample(self, start, stop, highlight_ids=None, highlight_color=HIGHLIGHT_COLOR):

        """
        Pass a range of measures (as integers) to print the given range (learn more at:  https://www.verovio.org/index.xhtml).

        For last measure you can also use '-1', thus for all measures:

        ```python
        piece.verovioPrintExample(1, -1)
        ```

        Pass a list of MEI xml:ids as `highlight_ids` to colour those notes
        (red by default; set `highlight_color` to change it). Each note's
        xml:id is its music21 `.id`, so ids can be gathered from the piece's
        notes, e.g. every note in the Tenor in measures 1-4:

        ```python
        objs = piece._getM21Objs()['Tenor'].dropna()
        ids = [n.id for n in objs if n.isNote and n.measureNumber <= 4]
        piece.verovioPrintExample(1, 4, highlight_ids=ids)
        ```
        """
        tk = self._verovioToolkit(page_width=3000)

        if stop == -1:
            meas = self.measures()
            stop = meas.iloc[-1].tolist()[0]

        mr = str(start) + "-" + str(stop)

        if stop < start:
            print("Check the measure range, the stop measure must be equal to or greater than the start measure")
        else:# select verovio measures and redo layout
            pages, found = self._verovioPages(tk, start, stop, highlight_ids, highlight_color)

            # get the number of pages and display the music
            print("Score:")
            for music in pages:
                print("File Name: ", self.file_name)
                print(self.metadata['composer'])
                print(self.metadata['title'])
                print("Measures: " + mr)
                display(HTML(music))
            self._reportHighlights(bool(highlight_ids), found)

    # July 2022 Addition for printing presentation types with Verovio
    def verovioPtypes(self, p_types=None, highlights=False, highlight_color=HIGHLIGHT_COLOR):
        """
        This function is used to display the results of the presentationTypes function
        in the Notebook with Verovio (learn more at:  https://www.verovio.org/index.xhtml).  Each excerpt begins with
        the first measure of the given presentation type and continues through four
        measures after the last entry.

        The function also displays metadata about each excerpt, drawn from the
        presentation type dataframe:  piece ID, composer, title, measure range,
        presentation type, voices in order of entry, number of entries, the soggetti
        , melodic entry intervals, time entry intervals.

        Parameters
        ----------
        p_types : pandas.DataFrame, optional
            The (optionally filtered) result of `piece.presentationTypes()`.
            None (default) runs `piece.presentationTypes()`.
        highlights : bool, optional (default False)
            If True, colour the notes of every entry's soggetto. Notes are
            counted with the `melodic_ngram_length` and `combine_unisons`
            settings that `presentationTypes()` recorded on the result, and the
            excerpt is extended if needed so the last entry is shown in full.
            Requires an MEI source.
        highlight_color : str, optional
            CSS colour for the highlighted notes (default red, '#d62728').

        Examples
        --------
        You must first run p_types to build the initial list of results and define
        these as a new variable name "p_types":

        ```python
        p_types = piece.presentationTypes()
        ```

        Note that there are many options in the presentationTypes methods to
        determine the length of soggetti, degree of head or body flex, status
        of unisons, whether to use main entries only (or moving window of soggetti)
        and status of hidden entries.)

        After any additional filtering, pass the results of that work to verovioPtypes:

        ```python
        piece.verovioPtypes(p_types)
        ```

        To show the notes of each entry in red:

        ```python
        piece.verovioPtypes(p_types, highlights=True)
        ```
        """
        tk = self._verovioToolkit(page_width=3000)
        print("Results:")
        # collect the metadata
        if p_types is None:
            p_types = self.presentationTypes()
        # how the soggetti were counted, so each entry is highlighted note for note
        pt_settings = get_settings(p_types).get('presentationTypes', {})
        combine_unisons = pt_settings.get('combine_unisons', False)
        before = 1 if pt_settings.get('end', False) else 0
        found_any = 0
        for p_type, row in p_types.iterrows():
            this_p_type = row["Presentation_Type"]
            p_voices = row["Voices"]
            n_voices = row["Number_Entries"]
            soggetti = row["Soggetti"]
            mint = row["Melodic_Entry_Intervals"]
            tint = row["Time_Entry_Intervals"]
            flexed = row["Flexed_Entries"]
            ml = row["Measures_Beats"]
            parallel = row["Parallel_Voice"]
            non_overlaps = row["Count_Non_Overlaps"]

            # build the measure range dictionary
            # Find the first and last items
            first_item = ml[0]
            last_item = ml[-1]

            # Split each item at '/' and take the first part as integer
            first_part_first_item = int(float(first_item.split('/')[0]))
            first_part_last_item = int(float(last_item.split('/')[0]))

            ids = []
            stop = first_part_last_item
            if highlights:
                n_ints = pt_settings.get('melodic_ngram_length') or len(soggetti[0])
                spans = [self._noteIdsInSpan(voice, offset, n_ints + 1, combine_unisons, before)
                         for offset, voice in zip(row["Offsets"], p_voices)]
                ids, span_range = self._mergeSpans(spans)
                if span_range:   # show the last entry's soggetto in full
                    stop = max(stop, int(span_range[1]))

            mr = str(first_part_first_item) + "-" + str(stop)

            # select measures in verovio, redo the layout and render
            pages, found = self._verovioPages(tk, first_part_first_item, stop, ids, highlight_color)
            found_any += found

            # print caption
            print("File Name: ", self.file_name)
            print(self.metadata['composer'])
            print(self.metadata['title'])
            print("Measures:", mr)
            print("Presentation Type: ", this_p_type)
            print("Voices: ", p_voices)
            print("Number of Entries: ", n_voices)
            print("Soggetti: ", soggetti)
            print("Melodic Entry Intervals: ", mint)
            print("Time Entry Intervals: ", tint )
            print("Flexed: ", flexed)
            print("Parallel Entries:", parallel)
            print("Number of Non-Overlapping Voices:", non_overlaps)
            # print the music
            for music in pages:
                # display(SVG(music))
                display(HTML(music))
        self._reportHighlights(highlights and len(p_types), found_any)

    # July 2022 Addition for printing hr types with Verovio
    def verovioHomorhythm(self, df=None, ngram_length=4, full_hr=True,
                          highlights=False, highlight_color=HIGHLIGHT_COLOR):
        '''
        Prints HR passages for a given piece with Verovio (learn more at:  https://www.verovio.org/index.xhtml), based on imported piece and
        other parameters.

        Parameters
        ----------
        df : pandas.DataFrame, optional
            None (default) runs `piece.homorhythm()` internally using
            `ngram_length` and `full_hr`. Alternatively, pass the (optionally
            filtered) result of `piece.homorhythm()` to render just those
            passages.
        ngram_length : int, optional (default 4)
            Determines the number of durations and syllables that must be in
            common among the voices in order to be marked as HR.
        full_hr : bool, optional (default True)
            When True the method will find any passage where _all active
            voices_ share the same durational ngram and syllables; if False
            the method will find any passage where even _two voices_ share
            the same durational ngram and the same syllables.
        highlights : bool, optional (default False)
            If True, colour the notes of the homorhythmic voices in each
            passage: for every row, `ngram_length` notes from the row's offset
            in each of its `hr_voices`. Requires an MEI source.
        highlight_color : str, optional
            CSS colour for the highlighted notes (default red, '#d62728').

        Examples
        --------
        ```python
        piece.verovioHomorhythm()
        ```

        Or with custom parameters:

        ```python
        piece.verovioHomorhythm(ngram_length=5, full_hr=False)
        ```

        To show the homorhythmic voices in red:

        ```python
        piece.verovioHomorhythm(highlights=True)
        ```

        It is also possible to run `piece.homorhythm()`, then filter the
        results in some way and pass those results to the print function:

        ```python
        # run hr function and convert hr['syllable_set'] to string
        hr = piece.homorhythm(ngram_length=6, full_hr=True).fillna('')
        hr["hr_voices"] = hr["hr_voices"].apply(lambda x: ', '.join(map(str, x))).copy()

        # supply names of voices. They must match the voice names in `piece.notes.columns()`
        chosen_voices = ["Tenor", "Bassus"]
        # filter the results for hr passages involving chosen voices:
        hr_with_chosen_voices = hr[hr.apply(lambda x: hr['hr_voices'].str.contains('|'.join(chosen_voices)))].dropna()

        # render just the hr_with_chosen_voices using `piece.verovioHomorhythm()`:
        piece.verovioHomorhythm(hr_with_chosen_voices)
        ```
        '''
        tk = self._verovioToolkit(page_width=3000)

        # Now get meas ranges and number of active voices
        if df is None:
            homorhythm = self.homorhythm(ngram_length=ngram_length, full_hr=full_hr)
        else:
            homorhythm = df
        hr_list = list(homorhythm.index.get_level_values('Measure').tolist())
        #Get the groupings of consecutive items
        short_list =sorted(list(set(hr_list)))
        li = [list(item) for item in consecutive_groups(short_list)]
        row_offsets = self._rowOffsets(homorhythm) if highlights else []
        found_any = 0

        # adjusts number of measures to display based on length of each span
        # of adjacent bars.
        # This matters for long 'n'
        for span in li:
            if ngram_length > 4:
                if len(span) == 1:
                    low, high = int(span[0]), int(span[0] + 3)
                else:
                    low, high = int(span[0]), int(span[-1] + 1)
            else:
                low, high = int(span[0]), int(span[-1] + 1)
            min_hr_count = 20
            max_hr_count = 0

            # for n in range(span[0], span[-1]+1):
            for n in range(int(span[0]), int(span[-1]) +  1):
                ma = 0
                mi = 20
                for item in homorhythm.loc[n]['hr_voices'].to_list():
                    if len(item) > ma:
                        ma = len(item)
                    if len(item) < mi:
                        mi = len(item)
                    if ma > max_hr_count:
                        max_hr_count = ma
                    if mi < min_hr_count:
                        min_hr_count = mi

            ids = []
            if highlights:
                in_span = homorhythm.index.get_level_values('Measure').isin(span)
                spans = []
                for (_, row), offset, keep in zip(homorhythm.iterrows(), row_offsets, in_span):
                    if not keep or offset is None:
                        continue
                    voices = row['hr_voices']
                    if isinstance(voices, str):   # e.g. joined with ', ' for filtering
                        voices = [v.strip() for v in voices.split(',') if v.strip()]
                    n_notes = int(row['ngram_length']) if 'ngram_length' in row.index else ngram_length
                    spans += [self._noteIdsInSpan(v, offset, n_notes) for v in voices]
                ids, span_range = self._mergeSpans(spans)
                if span_range:   # show the last passage in full
                    high = max(high, int(span_range[1]))

            # select verovio measures and redo layout for each passage
            pages, found = self._verovioPages(tk, low, high, ids, highlight_color)
            found_any += found
            # get the number of pages and display the music for each passage
            print("Results:")
            print("File Name: ", self.file_name)
            print(self.metadata['composer'])
            print(self.metadata['title'])
            print("HR Start Measure: ", span[0])
            print("HR Stop Measure: ", span[-1])
            print("Minimum Number of HR Voices: ", min_hr_count)
            print("Maximum Number of HR Voices: ", max_hr_count)

            for music in pages:
                display(SVG(music))
        self._reportHighlights(highlights and len(li), found_any)

    def verovioNgrams(self, df, highlights=False, highlight_color=HIGHLIGHT_COLOR,
                      combine_unisons=None, end=None):
        '''
        Display the passages behind a table of n-grams with Verovio (learn more
        at:  https://www.verovio.org/index.xhtml): one excerpt per row of `df`,
        covering the measures of every n-gram in that row, with a caption
        listing each voice's n-gram.

        Works with the results of `piece.ngrams()` on melodic intervals or
        notes, and of `piece.entries()`, with columns for single voices (part
        names, or staff numbers from `numberParts`). The index may be plain
        offsets, the 'First'/'Last' index of `ngrams(offsets='both')`, or a
        `detailIndex` with an Offset level or Measure and Beat levels.

        Filter the table first: a full n-gram table has a row for nearly every
        offset in the piece.

        Parameters
        ----------
        df : pandas.DataFrame
            The (filtered) n-grams to show.
        highlights : bool, optional (default False)
            If True, colour the notes of each n-gram. Requires an MEI source.
        highlight_color : str, optional
            CSS colour for the highlighted notes (default red, '#d62728').
        combine_unisons, end : bool, optional
            How the notes were counted. By default these are read from the
            settings that crim_intervals records on the result (the `notes()`
            combineUnisons and `melodic()` end settings); pass them only if
            those settings were lost, e.g. after reading the table from a CSV.

        Examples
        --------
        Show where one soggetto occurs, with its notes in red:

        ```python
        mel = piece.melodic(kind='d', end=False)
        ngrams = piece.ngrams(df=mel, n=4)
        soggetto = ('2', '2', '-3', '2')
        matches = ngrams[ngrams.isin([soggetto])].dropna(how='all')
        piece.verovioNgrams(matches, highlights=True)
        ```

        Or show each entry (n-grams that follow a rest):

        ```python
        entries = piece.entries(n=4)
        piece.verovioNgrams(entries.head(10), highlights=True)
        ```
        '''
        settings = get_settings(df)
        ng = settings.get('ngrams') or settings.get('entries') or {}
        melodic_settings = settings.get('melodic')
        if combine_unisons is None:
            combine_unisons = settings.get('notes', {}).get('combineUnisons', False)
        # n-grams of intervals span one more note than they have items; n-grams of
        # notes span exactly as many. Without settings, assume melodic intervals.
        is_melodic = melodic_settings is not None or 'notes' not in settings
        if end is None:
            end = melodic_settings.get('end', True) if melodic_settings else True
        mode = 'first' if 'First' in df.index.names else settings.get('ngrams', {}).get('offsets', 'first')
        n_setting = ng.get('n')

        def _span_args(cell):
            """(n_notes, before) for one n-gram cell."""
            if isinstance(cell, (tuple, list)):
                n = len(cell)
            elif isinstance(n_setting, int) and n_setting > 0:
                n = n_setting
            else:
                n = len(str(cell).split('_'))
            if not is_melodic:
                return n, (n - 1 if mode == 'last' else 0)
            n_notes = n + 1
            if mode == 'last':   # offset of the last interval: its second note, or its first
                return n_notes, (n_notes - 1 if end else n_notes - 2)
            return n_notes, (1 if end else 0)

        if len(df) > 100:
            print(f"Showing {len(df)} excerpts; filter the n-grams first to show fewer.")
        tk = self._verovioToolkit(page_width=3000)
        print("Results:")
        found_any = 0
        for offset, (_, row) in zip(self._rowOffsets(df), df.iterrows()):
            cells = row.dropna()
            cells = cells[[self._voiceName(c) is not None for c in cells.index]]
            if offset is None or cells.empty:
                continue
            spans = []
            for voice, cell in cells.items():
                n_notes, before = _span_args(cell)
                spans.append(self._noteIdsInSpan(voice, offset, n_notes, combine_unisons, before))
            ids, span_range = self._mergeSpans(spans)
            if span_range:
                low, high = int(span_range[0]), int(span_range[1])
            else:
                low = self._measureAtOffset(offset) or 1
                high = low + 1
            pages, found = self._verovioPages(tk, low, high, ids if highlights else (), highlight_color)
            found_any += found

            print("File Name: ", self.file_name)
            print(self.metadata['composer'])
            print(self.metadata['title'])
            print("Measures:", f"{low}-{high}")
            print("Offset:", offset)
            for voice, cell in cells.items():
                shown = ', '.join(map(str, cell)) if isinstance(cell, (tuple, list)) else cell
                print(f"{voice}: {shown}")
            for music in pages:
                display(HTML(music))
        self._reportHighlights(highlights and len(df), found_any)


# The following are NOT part of piece or other classes
# These are used part of visualization routines
# Do not delete!

def joiner(a):
    """This is used for visualization routines."""
    return tuple_to_string(a, separator='_')
def clean_melody_new(c):
    """This gets used for visualization routines."""
    first_soggetto = list(c[0])
    soggetto_as_word = joiner(first_soggetto)
    return soggetto_as_word

# For mass file uploads, only compatible for whole piece analysis, more specific tuning to come
class CorpusBase:
    # Need to consider whether users can input certain scores (which means needing urls selected too), or just to do all in the corpus automatically
    """
    A class for importing multiple scores at once.

    Attributes
    ----------
    paths : list
        list of file paths and urls of scores to be imported
        file paths MUST begin with a '/', otherwise they will be categoried as urls
    scores : list of music21.Score
        list of music21.Score objects- imported from urls and paths
    note_list : list of NoteListElement
        list of notes constructed from scores
    note_list_no_unisons : list of NoteListElement
        list of notes constructed from scores, combining unisons
    """

    def __init__(self, paths: list):
        """
        Parameters
        ----------
        paths : list
            list file paths/urls to mei files
            file paths MUST begin with a '/', otherwise they will be categoried as urls

        Raises
        ----------
        Exception
            If at least one score isn't succesfully imported, raises error
        """
        self.paths = paths
        self.scores = []  # store lists of ImportedPieces generated from the path above
        self.analyses = {'note_list': None}
        for path in paths:
            if type(path) == str:
                _score = importScore(path)
                if _score is not None:
                    self.scores.append(_score)
            else:   # path is already an ImportedPiece
                self.scores.append(path)

        if len(self.scores) == 0:
            print("Empty corpus created. Please import at least one score.")

    @staticmethod
    def _prevailing_key_sig(score):
        """
        Return a single score's prevailing (first-encountered) key signature,
        in music21's .sharps convention, or None if it has none.
        """
        ks = score.keySignatures().iloc[:, 0].dropna()
        return ks.iloc[0] if len(ks) else None

    def notes(self,
              combine_unisons_choice=True, 
              combine_rests_choice=False, 
              key_sig=False, 
              include_final=False):
        """
        Creates table of notes and rests in a corpus, one row per attack/rest
        offset and one column per numbered voice, with Composer/Title/Date
        columns prepended.

        Parameters
        ----------
        combine_unisons_choice : bool
            Passed to ImportedPiece.notes as `combineUnisons`. If True, consecutive
            attacks on the same pitch in a voice are combined. Default False there,
            but this wrapper defaults to True.
        combine_rests_choice : bool
            Passed to ImportedPiece.notes as `combineRests`. If True (the
            ImportedPiece default), consecutive rests in a voice are combined.
            Defaults to False here so that individual rests remain visible.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, and flatten it into a 'KeySig' column. Defaults to
            False to keep the existing index/columns unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece. Useful
            for corpus studies that group or filter results by mode/final.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func = ImportedPiece.notes  # <- NB there are no parentheses here
        list_of_dfs = self.batch(func=func,
                                  kwargs={'combineUnisons': combine_unisons_choice, 'combineRests': combine_rests_choice},
                                  metadata=False)
        if key_sig:
            func_ks = ImportedPiece.detailIndex
            list_of_dfs = self.batch(func=func_ks,
                                      kwargs={'df': list_of_dfs, 'measure': False, 'beat': False, 'key_sig': True},
                                      metadata=False)
        func1 = ImportedPiece.numberParts
        list_of_dfs = self.batch(func=func1,
                                  kwargs={'df': list_of_dfs},
                                  metadata=True)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_dfs = [df.assign(Final=final) for df, final in zip(list_of_dfs, finals)]

        nr = pd.concat(list_of_dfs)
        cols_to_move = ['Composer', 'Title', 'Date', 'Final'] if include_final else ['Composer', 'Title', 'Date']   
        nr = nr[cols_to_move + [col for col in nr.columns if col not in cols_to_move]]
        if key_sig:
            nr = nr.reset_index()
        return nr

    def note_scaled(self, 
                    combine_unisons_choice=True, 
                    combine_rests_choice=False, 
                    include_rests=False,
                    key_sig=False, 
                    include_final=False):
        """
        Count how often each pitch class occurs in each piece of a corpus
        (summed across all voices), with each count also scaled as a
        proportion of that piece's notes. Collects ImportedPiece.note_scaled
        for every piece.

        Parameters
        ----------
        combine_unisons_choice : bool, optional (default True)
            Passed to ImportedPiece.notes as `combineUnisons`: if True, repeated
            notes on the same pitch are counted as one.
        combine_rests_choice : bool, optional (default False)
            Passed to ImportedPiece.notes as `combineRests`: if True,
            consecutive rests are counted as one.
        include_rests : bool, optional (default False)
            Whether to count rests as a pitch class (labeled 'Rest'), or drop
            them and scale proportions over sounding notes only.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column giving each piece's prevailing key
            signature (music21 .sharps convention), repeated on every row for
            that piece.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final as a pitch
            class, repeated on every row for that piece.

        Returns
        -------
        pd.DataFrame
            One row per (PitchClass, piece), with 'Count' (number of notes),
            'Scaled' (proportion of the piece's total), 'Composer', 'Title'
            (and 'Final'/'KeySig' if requested). Same columns as
            `note_weights`, so it can be passed to `visualizations.radar_note_plot`.
        """
        list_of_dfs = self.batch(func=ImportedPiece.note_scaled,
                                 kwargs={'combine_unisons_choice': combine_unisons_choice,
                                         'combine_rests_choice': combine_rests_choice,
                                         'include_rests': include_rests,
                                         'key_sig': key_sig,
                                         'include_final': include_final},
                                 metadata=False)
        if not list_of_dfs:
            return pd.DataFrame(columns=['PitchClass', 'Count', 'Scaled', 'Composer', 'Title'])
        return pd.concat(list_of_dfs, ignore_index=True)

    def note_durs(self,
                  pitch_class=True,
                  aggregate=False,
                  key_sig=False,
                  include_final=True):
        """
        Calculate durations of notes in a corpus, by collecting
        ImportedPiece.note_durs for every piece.

        Parameters
        ----------
        pitch_class : bool, optional (default True)
            If True, the 'Notes' column holds pitch classes (via extract_letter,
            octave stripped) rather than full pitch-with-octave note names.
        aggregate : bool, optional (default False)
            If False (default), returns one row per individual note attack, with
            'Durs' being that single event's duration -- unchanged from this
            method's original behavior.
            If True, rows are grouped by (Composer, Title, Voice, Notes, and
            KeySig/Final if present) and 'Durs' becomes the *total* summed
            duration of that pitch/pitch-class in that voice for that piece --
            i.e. one row per piece/voice/pitch, useful for corpus studies like
            modal range/final analysis.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column giving each piece's prevailing key
            signature (ImportedPiece.keySignatures(), music21 .sharps
            convention), repeated on every row for that piece. Defaults to
            False, in which case the 'KeySig' column is omitted entirely.
        include_final : bool, optional (default True)
            If True (the original, default behavior), add a 'Final' column
            giving each piece's final tone (from ImportedPiece.final(),
            reduced to pitch class via extract_letter), repeated on every row
            for that piece. If False, the 'Final' column is omitted entirely.

        Returns
        -------
        pd.DataFrame
            Columns: Composer, Title, Date, Voice, Notes, Durs, plus 'Final'
            and/or 'KeySig' if the corresponding argument is True. Since these
            two columns are optional, callers that concatenate or otherwise
            combine results across calls with different key_sig/include_final
            settings should account for the resulting columns possibly being
            missing rather than assuming they are always present.
        """
        list_of_dfs = self.batch(func=ImportedPiece.note_durs,
                                 kwargs={'pitch_class': pitch_class, 'aggregate': aggregate,
                                         'key_sig': key_sig, 'include_final': include_final},
                                 metadata=False)
        if not list_of_dfs:
            return pd.DataFrame(columns=['Composer', 'Title', 'Date', 'Voice', 'Notes', 'Durs'])
        return pd.concat(list_of_dfs, ignore_index=True)

    @_records_settings('voice_ranges', ('top_n', 'final', 'voices'), inherit=())
    def voice_ranges(self, top_n=7, final=None, voices=None):
        """
        Return voice ranges for every piece in the corpus, as used to
        distinguish modal types. See `ImportedPiece.voice_ranges` for how the
        ranges are found.

        Composer and title metadata are added from the source files.

        Parameters
        ----------
        top_n : int, optional (default 7)
            How many of each voice's most prominent pitches to consider.
        final : str or list of str, optional
            Keep only pieces with this final (pitch class, e.g. 'G' or
            ['D', 'G']). Default: all pieces.
        voices : str, int, or list, optional
            Keep only these voices by staff number (1 = highest), e.g. 2 or
            ['1', '2']. Default: all voices.

        Returns
        -------
        pandas.DataFrame
            Columns: Composer, Title, Date, Voice, Final, LowestNote,
            HighestNote, Range. Pass this to `visualizations.voice_range_chart`
            to plot it.
        """
        list_of_dfs = self.batch(ImportedPiece.voice_ranges,
                                 kwargs={'top_n': top_n}, metadata=True)
        result = pd.concat(list_of_dfs, ignore_index=True)
        if final is not None:
            finals = [final] if isinstance(final, str) else list(final)
            result = result[result['Final'].isin(finals)]
        if voices is not None:
            voices = [voices] if isinstance(voices, (str, int)) else voices
            result = result[result['Voice'].isin([str(v) for v in voices])]
        cols = ['Composer', 'Title', 'Date', 'Voice', 'Final', 'LowestNote', 'HighestNote', 'Range']
        return result[cols].reset_index(drop=True)

    def melodic_species(self, limit_to_entries=True,
                        species_intervals=species_intervals_list,
                        four_five_dict=species_four_five_dict,
                        octave_dict=species_octave_dict,
                        final=None, voices=None):
        """
        Return melodic species (fourth/fifth species and the octave species
        they articulate) for every piece in the corpus. See
        `ImportedPiece.melodic_species` for how the intervals are found and
        classified.

        Composer, title, and date metadata are added from the source files.

        Parameters
        ----------
        limit_to_entries : bool, optional (default True)
            If True, keep only intervals that begin a melodic entry (start of
            piece, after a rest, or after a fermata).
        species_intervals : list of str, optional (default species_intervals_list)
            Directed diatonic melodic intervals to keep (e.g. '5', '-5', '4', '-4').
        four_five_dict : dict, optional (default species_four_five_dict)
            Maps note-and-interval labels (e.g. 'C_5') to fourth/fifth species.
        octave_dict : dict, optional (default species_octave_dict)
            Maps fourth/fifth species to octave species (e.g. 'CGC').
        final : str or list of str, optional
            Keep only pieces with this final (pitch class, e.g. 'G' or
            ['D', 'G']). Use music21 spelling for accidentals: 'B-' for
            B-flat, not 'Bb'. Default: all pieces.
        voices : str, int, or list, optional
            Keep only these voices by staff number (1 = highest), e.g. 2 or
            ['1', '2']. Default: all voices.

        Returns
        -------
        pandas.DataFrame
            Columns: Composer, Title, Date, Measure, Beat, Progress, Voice,
            System, Final, Interval, Species, Octave. 'Final' and 'Interval'
            use music21 spelling ('B-'), while the default 'Octave' labels
            use 'b' for flats ('BbFBb').

        Examples
        --------
        >>> corpus = CorpusBase(['https://crimproject.org/mei/CRIM_Model_0008.mei',
        ...                      'https://crimproject.org/mei/CRIM_Model_0009.mei'])
        >>> species_df = corpus.melodic_species()
        >>> species_df.groupby('Title')['Octave'].value_counts()
        """
        kwargs = {'limit_to_entries': limit_to_entries,
                  'species_intervals': species_intervals,
                  'four_five_dict': four_five_dict,
                  'octave_dict': octave_dict}
        # results are already in long format with a 'Voice' column (voices are
        # numbered inside the piece method), so skip batch's part numbering
        list_of_dfs = self.batch(ImportedPiece.melodic_species, kwargs=kwargs,
                                 metadata=True, number_parts=False)
        result = pd.concat(list_of_dfs, ignore_index=True)
        if final is not None:
            finals = [final] if isinstance(final, str) else list(final)
            result = result[result['Final'].isin(finals)]
        if voices is not None:
            voices = [voices] if isinstance(voices, (str, int)) else voices
            result = result[result['Voice'].isin([str(v) for v in voices])]
        cols = ['Composer', 'Title', 'Date', 'Measure', 'Beat', 'Progress', 'Voice',
                'System', 'Final', 'Interval', 'Species', 'Octave']
        return result[cols].reset_index(drop=True)

    def note_weights(self, 
                     include_rests=True, 
                     key_sig=False, 
                     include_final=False):
        """
        Calculate pitch class weights by duration in a corpus.
        Notes are grouped by pitch class and weighted by their total duration,
        yielding a scaled proportion for each pitch class per piece.

        Parameters
        ----------
        include_rests : bool, optional (default True)
            Whether to include rests as a pitch class (labeled 'Rest') in the
            weighting, or drop them and scale proportions over sounding notes only.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column giving each piece's prevailing key
            signature (ImportedPiece.keySignatures(), music21 .sharps
            convention), repeated on every row for that piece.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final as a pitch
            class (e.g. 'G', matching voice_ranges and melodic_species), repeated
            on every row for that piece. Useful for grouping or filtering by final.

        Returns
        -------
        pd.DataFrame
            One row per (PitchClass, piece), with 'Count' (summed duration),
            'Scaled' (proportion of the piece's total), 'Composer', 'Title'
            (and 'Final'/'KeySig' if requested). Same columns as `note_scaled`.
            Pass this to `visualizations.radar_note_plot`.
        """
        list_of_dfs = self.batch(func=ImportedPiece.note_weights,
                                 kwargs={'include_rests': include_rests, 'key_sig': key_sig,
                                         'include_final': include_final},
                                 metadata=False)
        if not list_of_dfs:
            return pd.DataFrame(columns=['PitchClass', 'Count', 'Scaled', 'Composer', 'Title'])
        return pd.concat(list_of_dfs, ignore_index=True)

    def mel(self, 
            kind_choice='d', 
            compound_choice=True, 
            directed_choice=True, 
            key_sig=False, 
            include_final=False):
        """
        Generate melodic intervals in a corpus.

        Parameters
        ----------
        kind_choice, compound_choice, directed_choice
            Passed through to ImportedPiece.melodic as `kind`, `compound`, `directed`.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func = ImportedPiece.melodic  # <- NB there are no parentheses here
        list_of_dfs = self.batch(func=func,
                                  kwargs={'kind': kind_choice,
                                          'compound': compound_choice,
                                          'directed': directed_choice},
                                  metadata=False)
        func1 = ImportedPiece.detailIndex
        list_of_detail_index_dfs = self.batch(func=func1,
                                               kwargs={'df': list_of_dfs, 'progress': True, 'key_sig': key_sig},
                                               metadata=False)
        func2 = ImportedPiece.numberParts
        list_of_dfs = self.batch(func=func2,
                                  kwargs={'df': list_of_detail_index_dfs},
                                  metadata=True)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_dfs = [df.assign(Final=final) for df, final in zip(list_of_dfs, finals)]

        mel = pd.concat(list_of_dfs)
        cols_to_move = ['Composer', 'Title', 'Date']
        mel = mel[cols_to_move + [col for col in mel.columns if col not in cols_to_move]]
        mel = mel.reset_index()
        return mel

    def har(self, kind_choice='d', compound_choice=True, directed_choice=True, key_sig=False, include_final=False):
        """
        Generate harmonic intervals in a corpus.

        Parameters
        ----------
        kind_choice, compound_choice, directed_choice
            Passed through to ImportedPiece.harmonic as `kind`, `compound`, `directed`.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func = ImportedPiece.harmonic  # <- NB there are no parentheses here
        list_of_dfs = self.batch(func=func,
                                  kwargs={'kind': kind_choice,
                                          'compound': compound_choice,
                                          'directed': directed_choice},
                                  metadata=False)
        func1 = ImportedPiece.detailIndex
        list_of_detail_index_dfs = self.batch(func=func1,
                                               kwargs={'df': list_of_dfs, 'progress': True, 'key_sig': key_sig},
                                               metadata=False)
        func2 = ImportedPiece.numberParts
        list_of_dfs = self.batch(func=func2,
                                  kwargs={'df': list_of_detail_index_dfs},
                                  metadata=True)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_dfs = [df.assign(Final=final) for df, final in zip(list_of_dfs, finals)]

        har = pd.concat(list_of_dfs)
        cols_to_move = ['Composer', 'Title', 'Date']
        har = har[cols_to_move + [col for col in har.columns if col not in cols_to_move]]
        har = har.reset_index()
        return har

    def contrapuntal_ngrams(self, 
                            ngram_length=3, 
                            key_sig=False, 
                            include_final=False):
        """
        Generate contrapuntal n-grams in a corpus.

        Parameters
        ----------
        ngram_length : int
            Passed through to ImportedPiece.ngrams as `n`.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func = ImportedPiece.ngrams  # <- NB there are no parentheses here
        list_of_dfs = self.batch(func=func,
                                  kwargs={'n': ngram_length},
                                  metadata=False)
        func1 = ImportedPiece.detailIndex
        list_of_detail_index_dfs = self.batch(func=func1,
                                               kwargs={'df': list_of_dfs, 'progress': True, 'key_sig': key_sig},
                                               metadata=False)
        func2 = ImportedPiece.numberParts
        list_of_dfs = self.batch(func=func2,
                                  kwargs={'df': list_of_detail_index_dfs},
                                  metadata=True)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_dfs = [df.assign(Final=final) for df, final in zip(list_of_dfs, finals)]

        ngrams = pd.concat(list_of_dfs)
        cols_to_move = ['Composer', 'Title', 'Date']
        ngrams = ngrams[cols_to_move + [col for col in ngrams.columns if col not in cols_to_move]]
        ngrams = ngrams.reset_index()
        return ngrams

    def melodic_ngrams(self,
                        ngram_length=4,
                        kind_choice='d',
                        compound_choice=True,
                        directed_choice=True,
                        end_choice=False,
                        metadata_choice=True,
                        include_offset=False,
                        key_sig=False,
                        include_final=False):
        """
        Generate melodic n-grams in a corpus.

        Parameters
        ----------
        ngram_length, kind_choice, compound_choice, directed_choice, end_choice
            Passed through to ImportedPiece.melodic/ImportedPiece.ngrams.
        metadata_choice : bool
            Whether to attach Composer/Title/Date columns.
        include_offset : bool
            Whether detailIndex should also include each row's raw offset.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func1 = ImportedPiece.melodic
        list_of_dfs = self.batch(func=func1, kwargs={'kind': kind_choice,
                                                      'compound': compound_choice,
                                                      'directed': directed_choice,
                                                      'end': end_choice}, metadata=False)
        func2 = ImportedPiece.ngrams
        list_of_melodic_ngrams = self.batch(func=func2, kwargs={'n': ngram_length, 'df': list_of_dfs}, metadata=False)
        func3 = ImportedPiece.detailIndex
        list_of_detail_index = self.batch(func=func3, kwargs={'offset': include_offset, 'df': list_of_melodic_ngrams, 'progress': True, 'key_sig': key_sig}, metadata=False)
        func4 = ImportedPiece.numberParts
        list_of_dfs = self.batch(func=func4,
                                  kwargs={'df': list_of_detail_index},
                                  metadata=metadata_choice)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_dfs = [df.assign(Final=final) for df, final in zip(list_of_dfs, finals)]

        corpus_mel_ngrams = pd.concat(list_of_dfs)
        cols_to_move = ['Composer', 'Title', 'Date']
        corpus_mel_ngrams = corpus_mel_ngrams[cols_to_move + [col for col in corpus_mel_ngrams.columns if col not in cols_to_move]]
        corpus_mel_ngrams = corpus_mel_ngrams.reset_index()
        return corpus_mel_ngrams

    def melodic_durational_ratios_ngrams(self, ngram_length=4,
                                          end_choice=False,
                                          kind_choice='d',
                                          compound_choice=True,
                                          directed_choice=True,
                                          metadata_choice=True,
                                          include_offset=False,
                                          key_sig=False,
                                          include_final=False):
        """
        Generate melodic n-grams with durational ratios in a corpus.

        Parameters
        ----------
        ngram_length, end_choice, kind_choice, compound_choice, directed_choice
            Passed through to ImportedPiece.melodic/ImportedPiece.durationalRatios/ImportedPiece.ngrams.
        metadata_choice : bool
            Whether to attach Composer/Title/Date columns.
        include_offset : bool
            Whether detailIndex should also include each row's raw offset.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func1 = ImportedPiece.melodic
        list_of_mel_dfs = self.batch(func=func1, kwargs={'kind': kind_choice,
                                                          'end': end_choice,
                                                          'compound': compound_choice,
                                                          'directed': directed_choice,
                                                          }, metadata=False)

        func2 = ImportedPiece.numberParts
        list_of_mel_dfs = self.batch(func=func2,
                                      kwargs={'df': list_of_mel_dfs},
                                      metadata=metadata_choice)

        func3 = ImportedPiece.durationalRatios
        list_of_dur_rat_dfs = self.batch(func=func3, kwargs={'end': end_choice}, metadata=False)
        # number the parts using func2 above
        list_of_dur_rat_dfs = self.batch(func=func2,
                                          kwargs={'df': list_of_dur_rat_dfs},
                                          metadata=False)
        # round the values
        list_of_dur_rat_dfs_rounded = []
        for df in list_of_dur_rat_dfs:
            df_rounded = df.apply(lambda x: x.astype('float64')).round(2)
            list_of_dur_rat_dfs_rounded.append(df_rounded)

        func4 = ImportedPiece.ngrams
        list_of_mel_dur_ngrams = self.batch(func=func4, kwargs={'n': ngram_length,
                                                                 'df': list_of_mel_dfs,
                                                                 'other': list_of_dur_rat_dfs_rounded}, metadata=False)
        list_of_mel_dur_rounded_no_tuple = []
        for df in list_of_mel_dur_ngrams:
            df_joined = df.map(lambda x: tuple_to_string(x, separator='_') if isinstance(x, tuple) else x)
            list_of_mel_dur_rounded_no_tuple.append(df_joined)

        func5 = ImportedPiece.detailIndex
        list_of_detail_index = self.batch(func=func5, kwargs={'offset': include_offset,
                                                               'df': list_of_mel_dur_rounded_no_tuple,
                                                               'progress': True,
                                                               'key_sig': key_sig},
                                                               metadata=metadata_choice)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_detail_index = [df.assign(Final=final) for df, final in zip(list_of_detail_index, finals)]

        corpus_mel_dur_rat_ngrams = pd.concat(list_of_detail_index)

        cols_to_move = ['Composer', 'Title', 'Date']
        corpus_mel_dur_rat_ngrams = corpus_mel_dur_rat_ngrams[cols_to_move + [col for col in corpus_mel_dur_rat_ngrams.columns if col not in cols_to_move]]
        corpus_mel_dur_rat_ngrams = corpus_mel_dur_rat_ngrams.reset_index()
        return corpus_mel_dur_rat_ngrams

    def harmonic_ngrams(self,
                         ngram_length=4,
                         kind_choice='d',
                         compound_choice=True,
                         directed_choice=True,
                         metadata_choice=True,
                         againstLow_choice=False,
                         include_offset=False,
                         key_sig=False,
                         include_final=False):
        """
        Generate harmonic n-grams in a corpus.

        Parameters
        ----------
        ngram_length, kind_choice, compound_choice, directed_choice, againstLow_choice
            Passed through to ImportedPiece.harmonic/ImportedPiece.ngrams.
        metadata_choice : bool
            Whether to attach Composer/Title/Date columns.
        include_offset : bool
            Whether detailIndex should also include each row's raw offset.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        func1 = ImportedPiece.harmonic
        list_of_dfs = self.batch(func=func1, kwargs={'kind': kind_choice,
                                                      'compound': compound_choice,
                                                      'directed': directed_choice,
                                                      'againstLow': againstLow_choice}, metadata=False)
        func2 = ImportedPiece.ngrams
        list_of_harmonic_ngrams = self.batch(func=func2, kwargs={'n': ngram_length, 'df': list_of_dfs}, metadata=False)
        func3 = ImportedPiece.detailIndex
        list_of_detail_index = self.batch(func=func3, kwargs={'offset': include_offset,
                                                               'df': list_of_harmonic_ngrams,
                                                               'progress': True,
                                                               'key_sig': key_sig}, metadata=False)
        func4 = ImportedPiece.numberParts
        list_of_dfs = self.batch(func=func4,
                                  kwargs={'df': list_of_detail_index},
                                  metadata=metadata_choice)
        if include_final:
            finals = self.batch(func=ImportedPiece.final, metadata=False)
            list_of_dfs = [df.assign(Final=final) for df, final in zip(list_of_dfs, finals)]

        corpus_har_ngrams = pd.concat(list_of_dfs)
        cols_to_move = ['Composer', 'Title', 'Date']
        corpus_har_ngrams = corpus_har_ngrams[cols_to_move + [col for col in corpus_har_ngrams.columns if col not in cols_to_move]]
        corpus_har_ngrams = corpus_har_ngrams.reset_index()
        return corpus_har_ngrams

    def sonority_ngrams(self,
                         ngram_length=4,
                         metadata_choice=True,
                         include_offset=False,
                         include_progress=True,
                         compound=True,
                         sort=False,
                         minimum_beat_strength=0.0,
                         key_sig=False,
                         include_final=False):
        """
        Generate sonority n-grams (plus bassline) in a corpus.  
        These are complex n-grams that combine the sonority (chord) formed by all tones sounding at each moment 
        the melodic interval formed by the low line (bass) of each sonority.
        
        We can also filter out any sonorities that occur on weak beats (below `minimum_beat_strength`).
        
        These sonority ngrams are very useful for finding block repetitions within and among pieces, regardless of the specific voices in which they are heard. 

        Parameters
        ----------
        ngram_length, compound, sort, minimum_beat_strength
            Passed through to ImportedPiece.sonorities/ImportedPiece.ngrams.
        metadata_choice : bool
            Whether to attach Composer/Title/Date columns.
        include_offset : bool
            Whether detailIndex should also include each row's raw offset.
        include_progress : bool
            Whether detailIndex should include the 0-1 progress-through-piece column.
        key_sig : bool, optional (default False)
            If True, add the prevailing system key signature (ImportedPiece
            .keySignatures(), music21 .sharps convention) to the row index via
            detailIndex, alongside Measure/Beat. Defaults to False to keep the
            existing index shape unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column giving each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
        """
        # Composer/Title/Date are always included, since they are what tell
        # the pieces apart; metadata_choice is kept for backward compatibility.
        kwargs = {'ngram_length': ngram_length, 'metadata_choice': True,
                  'include_offset': include_offset, 'include_progress': include_progress,
                  'compound': compound, 'sort': sort,
                  'minimum_beat_strength': minimum_beat_strength,
                  'key_sig': key_sig, 'include_final': include_final}
        list_of_dfs = self.batch(func=ImportedPiece.sonority_ngrams, kwargs=kwargs,
                                 metadata=False, number_parts=False)
        corpus_son_bass_ngrams = pd.concat(list_of_dfs, ignore_index=True)
        return corpus_son_bass_ngrams

    def cadences(self,
                 keep_keys=False,
                 voice_detail=False,
                 key_sig=False,
                 include_final=False):
        """
        Return cadences for all pieces in the corpus. Accepts the same parameters
        as `ImportedPiece.cadences`; see that method for the full column
        documentation.

        Parameters
        ----------
        keep_keys : bool, optional (default False)
            If True, include the 'Pattern' and 'Key' columns (the CVF/interval
            pattern and the cadenceLabels.csv regex that matched it). Note that
            this 'Key' is a lookup key for cadence-type classification, not a
            musical key.
        voice_detail : bool, optional (default False)
            If True, include the 'PartMap' column mapping each CVF letter to the
            staff position(s) that performed it, e.g. {'C': ['1'], 'T': ['3']}.
            Staff positions (not voice names) keep this comparable across pieces.
        key_sig : bool, optional (default False)
            If True, add a 'KeySig' column with the prevailing system key
            signature (music21 .sharps convention) at each cadence's
            perfection. Defaults to False to keep existing output unchanged.
        include_final : bool, optional (default False)
            If True, add a 'Final' column with each piece's final tone (from
            ImportedPiece.final()), repeated on every row for that piece.
            Defaults to False to keep existing output unchanged.

        Returns
        -------
        pd.DataFrame
            If none of the pieces in the corpus have any cadences, an empty
            DataFrame (with the expected columns) is returned. Pieces with no
            cadences are reported by title via a printed message rather than
            raising an error.
        """
        col_list = ['Composer', 'Title', 'Date', 'Measure', 'Beat', 'Offset']
        if keep_keys:
            col_list += ['Pattern', 'Key']
        col_list += ['CadType', 'Tone', 'CVFs']
        if voice_detail:
            col_list.append('PartMap')
        col_list += ['LeadingTones', 'Sounding', 'Low', 'RelLow', 'RelTone',
                     'Progress', 'SinceLast', 'ToNext']
        if key_sig:
            col_list.append('KeySig')
        if include_final:
            col_list.append('Final')

        func = ImportedPiece.cadences
        kwargs = {'keep_keys': keep_keys,
                  'voice_detail': voice_detail,
                  'key_sig': key_sig,
                  'include_final': include_final}
        list_of_dfs = self.batch(func=func, kwargs=kwargs, metadata=True)

        # Some pieces may have no cadences at all (an empty df from
        # ImportedPiece.cadences). Report these by title instead of letting
        # them silently vanish from the corpus results.
        missing_pieces = [score.metadata['title'] for df, score in zip(list_of_dfs, self.scores) if len(df) == 0]
        if missing_pieces:
            print('No cadences found in {} piece(s): {}'.format(len(missing_pieces), ', '.join(missing_pieces)))
        list_of_dfs = [df for df in list_of_dfs if len(df) > 0]

        if not list_of_dfs:
            print('No cadences found in the corpus')
            return pd.DataFrame(columns=col_list)

        corpus_cadences = pd.concat(list_of_dfs, ignore_index=False)
        corpus_cadences = corpus_cadences[col_list]
        return corpus_cadences

    def presentation_types(self,
                            limit_to_entries=True,
                            head_flex=1,
                            body_flex=0,
                            include_hidden_types=False,
                            combine_unisons=True,
                            melodic_ngram_length=4,
                            kind='d',
                            end=False):
        """
        Return presentation types for all pieces in the corpus.
        """
        func = ImportedPiece.presentationTypes  # <- NB there are no parentheses here
        kwargs = {'limit_to_entries': limit_to_entries,
                  'head_flex': head_flex,
                  'body_flex': body_flex,
                  'include_hidden_types': include_hidden_types,
                  'combine_unisons': combine_unisons,
                  'melodic_ngram_length': melodic_ngram_length,
                  'kind': kind,
                  'end': end}

        list_of_dfs = self.batch(func, kwargs, metadata=True)
        corpus_presentation_types = pd.concat(list_of_dfs)
        return corpus_presentation_types

    def tuple_to_list(self, value, separator=None, cast=None):
        """Convert tuple-like values to a list using the shared helper."""
        return tuple_to_list(value, separator=separator, cast=cast)

    def tuple_to_string(self, value, separator=', '):
        """Convert tuple-like values to a string using the shared helper."""
        return tuple_to_string(value, separator=separator)

    def batch(self, func, kwargs={}, metadata=True, number_parts=True, verbose=False):
        '''
        The batch method is a convenience function for running the same analysis 
        on all pieces in a `CorpusBase` object. It takes an unbound method from the 
        `ImportedPiece` class and applies it to each score in the corpus, returning a list of dfs with the results for each piece.  
        The list of dfs can be passed to a succession of methods (so that each piece in the corpus is processed separately).  
        In a final step the list of dfs can be concatenated to a single set of corpus results.
        
        Run the `func` on each of the scores in this `CorpusBase` object and
        return a list of the results. `func` should be a method from the
        ImportedPiece class. If you need to pass arguments to that function,
        pass them as a dictionary of keyword arguments with the kwargs
        parameter. These parameters will be the same for each ImportedPiece
        object as it gets the `func` applied to its score.

        When passing a parameter that is a dataframe, a different dataframe
        is needed for each piece in the corpus. This applies to the parameters
        called "df", "mask_df", and "other". In these cases you should pass a
        list of dataframes in batch's kwargs for that parameter. This makes it
        easy to chain uses of the `.`batch` method.

        By default, .batch will replace columns that consist of part names (like `.melodic()` results)
        or combinations of part names (like `.harmonic()` results) with numbers starting with "1" for
        the highest part on the staff, "2" for the second highest, etc. This is useful when combining
        results from pieces with parts that have different names. You can override this and keep the
        original part names in the columns by setting the `number_parts` parameter to False.

        Parameters
        ----------
        func : callable
            An unbound method from the ImportedPiece class, e.g.
            `ImportedPiece.notes` (note: no parentheses).
        kwargs : dict, optional
            Keyword arguments to pass to `func` for each piece. Only include
            the parameters you need to override. Dataframe-valued parameters
            ("df", "mask_df", "other") should be passed as a list of
            dataframes, one per piece in the corpus.
        metadata : bool, optional (default True)
            Whether to add Composer/Title/Date columns to each result.
        number_parts : bool, optional (default True)
            Whether to replace part-name columns with numbers ("1" for the
            highest part on the staff, "2" for the second highest, etc.) so
            that results from pieces with differently named parts can be
            combined. Pass False to keep the original part names.
        verbose : bool, optional (default False)
            If True, prints the function being called and the piece being
            analyzed as the batch runs. Useful for pinpointing a piece that
            triggers a bug.

        Returns
        -------
        list
            One result per piece in the corpus, in the order of `self.scores`.

        Examples
        --------
        Basic analysis with no added parameters:

        ```python
        corpus = CorpusBase(['https://crimproject.org/mei/CRIM_Mass_0014_3.mei',
                             'https://crimproject.org/mei/CRIM_Model_0009.mei'])
        func = ImportedPiece.notes  # <- NB there are no parentheses here
        list_of_dfs = corpus.batch(func)
        ```

        Passing some parameters to `func` calls. Note that you only add the
        parameters to kwargs that you need to pass. This example returns a
        list of dataframes of the melodic intervals of each piece in the
        corpus, and in this case will be chromatic and undirected intervals
        because of parameters passed in kwargs.

        ```python
        corpus = CorpusBase(['https://crimproject.org/mei/CRIM_Mass_0014_3.mei',
                             'https://crimproject.org/mei/CRIM_Model_0009.mei'])
        func = ImportedPiece.melodic  # <- NB there are no parentheses here
        kwargs = {'kind': 'c', 'directed': False}
        list_of_dfs = corpus.batch(func, kwargs)
        ```

        Using batch to count the cadence types from multiple pieces:

        ```python
        corpus = CorpusBase(['https://crimproject.org/mei/CRIM_Mass_0014_3.mei',
                             'https://crimproject.org/mei/CRIM_Model_0009.mei'])
        list_of_dfs = corpus.batch(ImportedPiece.cadences, metadata=False)
        combined_df = pd.concat(list_of_dfs, ignore_index=True)
        # Get the number of each type of cadence observed:
        cadTypeCounts = combined_df['CadType'].value_counts()
        # Get the number of cadences per Beat level:
        cadTypeCounts = combined_df['Beat'].value_counts()
        ```

        Using .batch to first get the melodic intervals of each piece in a
        corpus, and then pass that list of dataframes on to get melodic
        ngrams for each piece:

        ```python
        corpus = CorpusBase(['https://crimproject.org/mei/CRIM_Mass_0014_3.mei',
                             'https://crimproject.org/mei/CRIM_Model_0009.mei'])
        func1 = ImportedPiece.melodic
        # NB: you would probably want to set metadata to False for most preliminary results
        list_of_dfs = corpus.batch(func=func1, kwargs={'end': False}, metadata=False)
        func2 = ImportedPiece.ngrams
        list_of_melodic_ngrams = corpus.batch(func=func2, kwargs={'n': 4, 'df': list_of_dfs})
        ```

        Overriding `number_parts`:

        ```python
        list_of_dfs_with_numbers_for_part_names = corpus.batch(ImportedPiece.melodic)
        list_of_dfs_with_original_part_names = corpus.batch(ImportedPiece.melodic, number_parts=False)
        ```
        '''
        post = []
        dfs = ('df', 'mask_df', 'other')
        _kwargs = {key: val for key, val in kwargs.items() if key not in dfs}
        list_args = {key: val for key, val in kwargs.items() if key in dfs}
        if verbose:
            print('\nRunning {} analysis on {} pieces:'.format(func.__name__, len(self.scores)))
        # these methods either have no part-name columns or number their own voices
        if number_parts and func.__name__ in ('cadences', 'presentationTypes', 'lowLine', 'highLine',
                                              'final', 'voice_ranges', 'melodic_species',
                                              'note_weights', 'note_scaled', 'note_durs'):
            number_parts = False
        for i, score in enumerate(self.scores):
            if verbose:
                print('\t{}: {}'.format(i + 1, score.metadata['title']))
            largs = {key: val[i] for key, val in list_args.items()}
            df = func(score, **_kwargs, **largs)
            if isinstance(df, pd.DataFrame):
                # numberParts returns a renamed copy; otherwise copy explicitly, so
                # adding metadata below never alters the piece's cached results
                df = score.numberParts(df) if number_parts else df.copy()
                if metadata:
                    df[['Composer', 'Title', 'Date']] = score.metadata['composer'], score.metadata['title'], score.metadata['date']
            post.append(df)
        return post

    def modelFinder(self, 
                    models=None, 
                    masses=None, 
                    n=4, 
                    thematic=True, 
                    anywhere=True):
        """
        Searches for pieces that may be models of one or more masses. This method returns a
        "driving distance table" showing how likely each model was a source for each mass. This
        is represented by a score 0-1 where 0 means that this relationship was highly unlikely
        and 1 means that the the two are highly likely to be related in this way (or that a
        piece was compared to itself). 
        
        Specifically, the value is the percentage of the mass's
        thematic (i.e. recurring) melodies can be found as thematic melodies from the model. The
        specific number of times they appear in the model is not considered, provided that it is
        at least two.

        You can optionally pass a `CorpusBase` object as the `models` and/or `masses` parameters.
        If you do, the `CorpusBase object you pass will be used as that group of pieces in the
        analysis. If either or both of these parameters is omitted, the calling CorpusBase
        object's scores will be used. For clarity, the "calling" `CorpusBase` object is what goes
        to the left of the period in: `calling_corpus.modelFinder(...)`
        Since the calling `CorpusBase` object's scores are used if the `models` and/or `masses`
        parameters are omitted, this means that if you omit both, i.e.

        ```python
        calling_corpus.modelFinder()
        ```

        ... this will compare every score the corpus to every other score in the corpus. You
        should do this if you want to be able to consider every piece a potential model and
        a potential derivative mass.

        Examples
        --------
        ```python
        model_list = ['https://crimproject.org/mei/CRIM_Model_0010.mei',
              'https://crimproject.org/mei/CRIM_Model_0011.mei',
             'https://crimproject.org/mei/CRIM_Model_0014.mei']
        mass_list = ['https://crimproject.org/mei/CRIM_Mass_0008_1.mei',
             'https://crimproject.org/mei/CRIM_Mass_0008_2.mei',
              'https://crimproject.org/mei/CRIM_Mass_0008_3.mei']

        mod_corp = CorpusBase(model_list)
        mass_corp = CorpusBase(mass_list)
        cross_plot = mod_corp.modelFinder(masses=mass_corp, models=mod_corp)
        cross_plot
        ```
        """
        if models is None:
            models = self
        if masses is None:
            masses = self

        # get entries from all the models
        notes = models.batch(ImportedPiece.notes, number_parts=False, metadata=False, kwargs={'combineUnisons': True})
        mel = models.batch(ImportedPiece.melodic, number_parts=False, metadata=False, kwargs={'df': notes, 'kind': 'd', 'end': False})
        entries = models.batch(ImportedPiece.entries, number_parts=False, metadata=False,
                               kwargs={'df': mel, 'n': n, 'thematic': thematic, 'anywhere': anywhere})

        # get entries from the masses
        mass_notes = masses.batch(ImportedPiece.notes, number_parts=False, metadata=False, kwargs={'combineUnisons': True})
        mass_mel = masses.batch(ImportedPiece.melodic, number_parts=False, metadata=False, kwargs={'df': mass_notes, 'kind': 'd', 'end': False})
        mass_entries = masses.batch(ImportedPiece.entries, number_parts=False, metadata=False,
                                    kwargs={'df': mass_mel, 'n': n, 'thematic': thematic, 'anywhere': anywhere})
        res = pd.DataFrame(columns=list(model.file_name for model in models.scores), index=list(mass.file_name for mass in masses.scores))
        res.columns.name = 'Model'
        res.index.name = 'Mass'
        for i, model in enumerate(models.scores):
            mod_patterns = entries[i].stack().unique()
            for j, mass in enumerate(masses.scores):
                stack = mass_entries[j].stack()
                hits = stack[stack.isin(mod_patterns)]
                if len(stack.index):
                    percent = len(hits.index) / len(stack.index)
                    res.at[mass.file_name, model.file_name] = percent
        return res

    def derivativeAnalyzer(self, df=None, n=10):
        '''
        Find the top n masses with the highest derivation scores for each model in a table of `.modelFinder results.
        The scores from the different movements in each mass are averaged together to get a single score for each
        model-mass pair. The `df` parameter should be the results from the `modelFinder` method. If it is left as the
        default value of None, it will be replaced with the results of the `modelFinder on this corpus with the
        default settings.'''
        if df is None:
            _df = self.modelFinder()
        else:
            _df = df.copy()
        _df.dropna(inplace=True, how='all')
        _df.index = [i.rsplit('_', 1)[0].split('_', 1)[1] if 'Mass' in i else i.split('_', 1)[1] for i in _df.index]
        means = _df.groupby(level=0, sort=False).mean()
        if n > len(means.index):
            print('\nYou used an n of size {} but only passed a corpus with {} masses in it. Returning all results ranked.\n'.format(n, len(means.index)))
            n = len(means.index)
        cols = []
        for col in means.columns:
            topDerivatives = means[col].nlargest(n).round(4)
            cols.append([(i, topDerivatives[i]) for i in topDerivatives.index])
        res = pd.DataFrame(cols, columns=range(1, n+1), index=_df.columns).T
        res.index.set_names('Rank', inplace=True)
        return res

    def moduleFinder(self, models=None, masses=None, n=4, ic=False):
        """
        Like the `modelFinder, this compares a corpus of pieces, returning
        a table of percentages of shared ngrams.

        In this case the ngrams are contrapuntal modules.

        You can optionally pass a `CorpusBase` object as the `models` and/or `masses` parameters.
        If you do, the `CorpusBase` object you pass will be used as that group of pieces in the
        analysis. If either or both of these parameters is omitted, the calling `CorpusBase`
        object's scores will be used. For clarity, the "calling" `CorpusBase` object is what
        goes to the left of the period in: `calling_corpus.moduleFinder(...)`
        Since the calling ``CorpusBase` object's scores are used if the `models` and/or `masses`
        parameters are omitted, this means that if you omit both, i.e.

        ```python
        calling_corpus.moduleFinder()
        ```

        ... this will compare every score the corpus to every other score in the corpus. You
        should do this if you want to be able to consider every piece a potential model and a
        potential derivative mass.

        Examples
        --------
        ```python
        model_list = ['https://crimproject.org/mei/CRIM_Model_0010.mei',
              'https://crimproject.org/mei/CRIM_Model_0011.mei',
             'https://crimproject.org/mei/CRIM_Model_0014.mei']
        mass_list = ['https://crimproject.org/mei/CRIM_Mass_0008_1.mei',
             'https://crimproject.org/mei/CRIM_Mass_0008_2.mei',
              'https://crimproject.org/mei/CRIM_Mass_0008_3.mei']

        mod_corp = CorpusBase(model_list)
        mass_corp = CorpusBase(mass_list)
        cross_plot = mod_corp.moduleFinder(masses=mass_corp, models=mod_corp)
        cross_plot
        ```
        """
        if models is None:
            models = self
        if masses is None:
            masses = self
        res = pd.DataFrame(columns=list(model.file_name for model in models.scores), index=list(mass.file_name for mass in masses.scores))
        res.columns.name = 'Model'
        res.index.name = 'Mass'

        if not ic:
            # get modules at entries from all the models using helper
            model_modules = models.batch(ImportedPiece._entry_ngram_helper, kwargs={'n': n}, metadata=False)
            # get modules at entries from the masses using helper
            mass_modules = masses.batch(ImportedPiece._entry_ngram_helper, kwargs={'n': n}, metadata=False)
        else:   # ic == True
            model_modules = models.batch(ImportedPiece.ngrams, kwargs={'n': n, 'held': '1', 'exclude': [], 'show_both': True}, metadata=False)
            mass_modules = masses.batch(ImportedPiece.ngrams, kwargs={'n': n, 'held': '1', 'exclude': [], 'show_both': True}, metadata=False)

        for i, model in enumerate(models.scores):
            mod_patterns = model_modules[i].stack()
            mod_patterns = mod_patterns[~mod_patterns.str.contains('Rest')].unique()
            if ic:
                copy = pd.Series(mod_patterns)
                reduced_patterns = []
                while len(copy.index):
                    reduced_patterns.append(copy.iat[0])
                    variants = model.ic(module=copy.iat[0], df=model_modules[i])
                    copy = copy[~copy.isin(variants.stack().unique())]
                mod_patterns = reduced_patterns
            for j, mass in enumerate(masses.scores):
                if ic and mass.file_name == model.file_name:
                    res.at[mass.file_name, model.file_name] = 1
                    continue
                df = mass_modules[j]
                df = df[df.map(lambda cell: 'Rest' not in cell, na_action='ignore')].dropna(how='all')
                stack = df.stack()
                if not ic:
                    hits = stack[stack.isin(mod_patterns)]
                else:   # ic == True
                    ic_targets = []
                    for patt in mod_patterns:
                        temp = mass.ic(module=patt, df=mass_modules[j])
                        ic_targets.append(temp.stack().unique())
                    unique_targets = np.unique(np.concatenate(ic_targets))
                    hits = stack[stack.isin(unique_targets)]
                if len(stack.index):
                    percent = len(hits.index) / len(stack.index)
                    res.at[mass.file_name, model.file_name] = percent

        return res

    def compareCadenceRadarPlots(self, 
                                 combinedType=False, 
                                 sounding=None, 
                                 displayAll=True, 
                                 customOrder=None, 
                                 renderer=""):

        '''
        Parameters Overview:

        * combinedType: if set to True, the Cadences would be classified based on both their Type and Tone. If set to False, only Tone will be used. False by default
        * sounding: specify how many voices are sounding (optional). Takes an integer input. Set to None by default
        * displayAll: if set to True, the chart will display all pitches in the Default (Fifth) or Custom order
        * customOrder: the custom order parameter. Takes in a List of Strings
        * renderer: specify what renderer to be used for the plot (options include but are not limited to "svg", "iframe", "png", "notebook" etc

        Examples
        --------
        ```python
        compareCadenceRadarPlots(combinedType=False, displayAll=True, renderer="iframe")
        ```
        '''

        # specifying the Default order:
        order_array = ["D", "A", "E", "B", "F#", "Db", "Ab", "Eb", "Bb", "F", "C", "G"]

        # accepting a custom order (if customOrder)
        if customOrder != None:
            order_array = customOrder

        # creating an empty DataFrame
        data = pd.DataFrame()

        # iterating
        for piece_item in self.scores:

            # get Piece cadences
            loop_cadences = piece_item.cadences()

            # check if empty
            if len(loop_cadences) == 0:
                print("No cadences found in the piece: " + piece_item.metadata["title"])
                continue

            # filter for sounding (if sounding)
            if sounding != None:
                loop_cadences = loop_cadences[loop_cadences["Sounding"] == sounding]
                if len(loop_cadences) == 0:
                    print("No cadences with given number of voices Sounding found in the piece: " + piece_item.metadata["title"])
                    continue

            # create Combined Type (if combinedType)
            if combinedType:
                loop_cadences["Combined_Type"] = loop_cadences["Tone"] + "_" + loop_cadences["CadType"]
                selected_type = "Combined_Type"
            else:
                selected_type = "Tone"

            # groupby: Selected Type
            loop_group = pd.DataFrame(loop_cadences.groupby([selected_type]).size().reset_index(name='Count'))
            # assign Piece Title
            loop_group["Piece"] = piece_item.metadata["title"]

            # making sure grapher graphs in order (before displaying in order)
            if displayAll and selected_type == "Tone":
                loop_group['Tone'] = pd.Categorical(loop_group.Tone, categories=order_array, ordered=True)
                loop_group = loop_group.sort_values(by='Tone')

            # concat
            data = pd.concat([loop_group, data], ignore_index=True)

        if len(data) == 0:
            print("No cadences found in the corpus")
            return None

        # display all categories (if displayAll)
        if displayAll and selected_type == "Tone":
            fig = px.line_polar(data, r="Count", theta=selected_type, color="Piece", category_orders={"Tone": order_array}, line_close=True)
        else:
            if combinedType:
                sort_order = sorted(data["Combined_Type"].unique())
                fig = px.line_polar(data, r="Count", theta=selected_type, color="Piece", category_orders={"Combined_Type": sort_order}, line_close=True)
            else:
                fig = px.line_polar(data, r="Count", theta=selected_type, color="Piece", line_close=True)
        # chart title
        fig.update_layout(title_text=("Cadence Distribution Comparison"))
        if renderer == "streamlit":
            return fig
        else:
            fig.show()

    # setting up the figure size:
    def _plot_default(self):

        """
        Set sns plot size for cadence progress tool.
        """
        if '_plot_default' not in self.analyses:
            sns.set_theme(rc={'figure.figsize':(15,9)})
            self.analyses['_plot_default'] = True

    def compareCadenceProgressPlots(self, 
                                    includeType=False, 
                                    cadTone=None, 
                                    cadType=None, 
                                    includeLegend=True, 
                                    customOrder=None, 
                                    renderer=""):

        '''
        Parameters Overview:

        * includeType: if set to True, the Cadence markers would be set based on both their Type. If set to False, a universal (round) marker will be used
        * cadTone: specify the Tone of cadences to explore. Takes an String input. Set to None by default
        * cadType: specify the Type of cadences to explore. Takes an String input. Set to None by default
        * customOrder: specify a custom order to be used for the plot (a dictionary: e.g. {"A":0, "B":1 ...}
        * includeLegend: flag to display legend; Default set to True

        Examples
        --------
        ```python
        compareCadenceProgressPlots(includeType=True)
        ```
        '''

        # runs sns plot layout
        self._plot_default()

        # defining a palette for the pieces
        colors_array = sns.color_palette(n_colors=len(self.scores), as_cmap=True)
        color_pointer = 0
        patch_set = []
        type_patch_array = []

        # creating the piece legend
        for i in range(len(self.scores)):
            patch_set.append(mpatches.Patch(color=colors_array[i], label=self.scores[i].metadata["title"]))
        piece_legend = plt.legend(handles=patch_set, loc='upper left')

        # looking for unique Types
        unique_types_array = []

        # defining markers for Cadence Types
        cadence_type_dict = {"Clausula Vera": "o", "Abandoned Clausula Vera": "v", "Evaded Clausula Vera": "^",
                    "Authentic" : "<", "Evaded Authentic": ">", "Abandoned Authentic": "8", "Double Leading Tone" : "s",
                    "Evaded Double Leading Tone": "p", "Abandoned Double Leading Tone": "P", "Phrygian Clausula Vera": "d",
                    "Altizans Only": "h", "Evaded Altizans Only": "H", "Leaping Contratenor": "X", "Reinterpreted": "D", "Phrygian": "d", "Quince": ".", "None": "*"}

        # defining the default order or accepting the custom order
        if customOrder == None:
            order_dict = {"Eb":0, "Bb":1, "F":2, "C":3, "G":4, "D":5, "A":6, "E":7, "B":8, "F#":9, "C#":10, "Ab":11}
        else:
            order_dict = customOrder

        # piece loop
        for piece_item in self.scores:

            # get cadences
            loop_cadences = piece_item.cadences()

            # pick color
            local_color = colors_array[color_pointer]
            color_pointer += 1

            # check for a lookup type
            if cadType != None:
                loop_cadences = loop_cadences[loop_cadences["CadType"] == cadType]

            # check for a lookup tone
            if cadTone != None:
                loop_cadences = loop_cadences[loop_cadences["Tone"] == cadTone]

            # check if empty
            if len(loop_cadences) < 1:
                print("No cadences found in: " + piece_item.metadata["title"])
                continue

            # convert Tone to a Numerical
            loop_cadences["Numerical"] = loop_cadences["Tone"].apply(lambda x: order_dict.get(x))

            # include Type (if includeType)
            if includeType:
                loop_cadences["CadType"] = loop_cadences["CadType"].fillna("None")
                sns.scatterplot(x=loop_cadences['Progress'], y=loop_cadences['Numerical'], style=loop_cadences["CadType"], markers=cadence_type_dict, s=140, color=local_color)
                unique_types_array.extend(loop_cadences["CadType"].unique().tolist())
            else:
                plt.scatter(x=loop_cadences['Progress'], y=loop_cadences['Numerical'], s=140, color=local_color)

        # produce y Ticks and Labels
        plt.yticks(ticks=list(order_dict.values()), labels=list(order_dict.keys()))

        # producing the Type Legend (if includeType)
        if includeType:
            type_patches = list(set(unique_types_array))
            for type_item in type_patches:
                type_patch_array.append(mlines.Line2D([0], [0], marker=cadence_type_dict[type_item], color='black', label=type_item, markerfacecolor='black', markersize=10, linewidth=0))
                plt.legend(handles=type_patch_array)

        # producing the Legend (if includeLegend)
        if includeLegend:
            plt.title("Cadence Progress Comparison")
            plt.gca().add_artist(piece_legend)
        plt.ylabel("Cadence Tone")
        if renderer == "streamlit":
            return plt
        else:
            plt.show()

    def _patternToSeries(self, pattern):
        output_list = []
        output_list.append(0)
        output_list.append(pattern[0])
        for i in range(1, len(pattern)):
            output_list.append(sum(pattern[0:i]) + pattern[i])
        return output_list

    def _createGraphList(self, pattern_list):
        '''
        helper function for graphing interval families
        '''
        graph_list = []
        for item in pattern_list:
            if not isinstance(item, (tuple, str)):
                print("Intervals are not of type: String or Tuple")
                return None
            temp_item = tuple_to_list(item, cast=int)
            graph_list.append(self._patternToSeries(temp_item))
        return graph_list

    def compareIntervalFamilies(self, 
                                length=4, 
                                combineUnisons=True, 
                                kind="d", 
                                end=False, 
                                variableLength=False,
                                suggestedPattern=None, 
                                useEntries=True, 
                                arriveAt=None, 
                                includeLegend=True, 
                                renderer=""):

        '''
        It is possible to select:

        ```python
        length=4
        combineUnisons=True
        kind="d"
        end=False
        variableLength=False
        suggestedPattern=None
        useEntries=True
        ```

        Examples
        --------
        Comparing the Interval Families with `length=4` and `useEntries=True` by default:

        ```python
        compareIntervalFamilies(length=4)
        ```

        Another useful option is `variableLength=True`, therefore including **all unique patterns up to the specified length**:

        ```python
        compareIntervalFamilies(length=4, variableLength=True)
        ```

        We can narrow down patterns of interested by specifying `suggestedPattern=Tuple(Str*)`, for example looking for **all patterns that start with `-2, -2`**:

        ```python
        compareIntervalFamilies(length=4, variableLength=True, suggestedPattern=("4", "2"))
        ```
        '''

        # runs sns plot layout
        self._plot_default()

        if length < 1:
            print("Please use length >= 1")
            return None

        if kind not in ["d", "z", "c"]:
            print("\n Warning: you might encounter an error due to using an uncommon interval kind. \n Currently, we have been working with \"z\", \"d\", and \"c\"")

        number_of_patterns = 0
        colors_array = sns.color_palette(n_colors=length, as_cmap=True)
        color_pointer = 0
        patch_array = []
        for piece_item in self.scores:
            local_color = colors_array[color_pointer]
            color_pointer += 1
            patch_array.append(mpatches.Patch(color=local_color, label=piece_item.metadata["title"]))
            local_ngrams = pd.DataFrame(columns=piece_item.notes().columns)

            if variableLength:
                loop_start = 1
            else:
                loop_start = length

            for i in range(loop_start, length + 1):
                loop_notes = piece_item.notes(combineUnisons=combineUnisons)
                loop_melodic = piece_item.melodic(df=loop_notes, kind=kind, end=end)
                if useEntries:
                    loop_ngrams = piece_item.entries(df=loop_melodic, n=int(i), exclude=["Rest"]).fillna('')
                else:
                    loop_ngrams = piece_item.ngrams(df=loop_melodic, n=int(i), exclude=["Rest"]).fillna('')
                # TODO: try to move this out of the loop and just concat once if possible
                local_ngrams = pd.concat([local_ngrams, loop_ngrams])

            total_unique_ngrams_list = list(filter(lambda x: x != "", list(set(local_ngrams.values.flatten().tolist()))))

            if suggestedPattern:
                matching_unique_ngrams_list = list(map(lambda x: x if ",".join(x).startswith(",".join(suggestedPattern)) else "", total_unique_ngrams_list))
                total_unique_ngrams_list = list(filter(lambda x: x != "", matching_unique_ngrams_list))
                if len(total_unique_ngrams_list) < 1:
                    print("No patterns matching the suggestedPattern found in: " + piece_item.metadata["title"])
                    continue

            graph_pattern_list = self._createGraphList(total_unique_ngrams_list)

            if arriveAt != None:
                graph_pattern_list = list(filter(lambda x: x[-1] == arriveAt, graph_pattern_list))
                if len(graph_pattern_list) < 1:
                    print("No patterns arriving at arriveAt found in: " + piece_item.metadata["title"])
                    continue

            number_of_patterns += len(graph_pattern_list)
            for single_pattern in graph_pattern_list:
                plt.plot(single_pattern, alpha=0.35, lw=6, color=local_color)

        plt.yticks(np.arange(-15, 15, 1.0))
        plt.xticks(np.arange(0, length + 1, 1.0))
        if includeLegend:
            plt.title("Total Number of Patterns: " + str(number_of_patterns))
            plt.legend(handles=patch_array)
        if renderer == "streamlit":
            return plt
        else:
            plt.show()
    