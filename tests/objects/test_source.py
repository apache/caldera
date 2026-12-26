from app.objects.c_source import Source, SourceSchema


def test_source_keeps_adjustments():
    adjustments = {'ability': {'host.file.path': [{'value': 'v', 'offset': 2}]}}
    loaded = SourceSchema().load(dict(id='1', name='s', adjustments=adjustments))
    ram = dict(sources=[])
    Source(id='1', name='s').store(ram)
    loaded.store(ram)
    stored = ram['sources'][0]
    assert [a.offset for a in stored.adjustments] == [2]
    assert [a.offset for a in SourceSchema().load(SourceSchema().dump(stored)).adjustments] == [2]
