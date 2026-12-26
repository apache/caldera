from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_fact import Fact


def test_unique_is_the_same_for_equal_relationships():
    def build():
        return Relationship(Fact(trait='a', value='1'), 'has', Fact(trait='b', value='2'))
    assert build().unique == build().unique == 'a1hasb2'
