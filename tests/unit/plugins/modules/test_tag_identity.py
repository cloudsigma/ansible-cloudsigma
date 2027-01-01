import unittest
from tests.unit.plugins.modules import test_tag_module as fixture


class TagIdentityTests(unittest.TestCase):
    def test_invalid_response_and_duplicate_uuid_cannot_select_a_delete(self):
        case = fixture.TagTests()
        for rows in ([{'name': 'web', 'uuid': 'invalid'}],
                     [{'name': 'web', 'uuid': fixture.TAG}, {'name': 'duplicate', 'uuid': fixture.TAG}]):
            result, api = case.invoke(case.base(state='absent', name='web'), rows)
            self.assertTrue(result['failed'])
            self.assertEqual([x[0] for x in api.calls], ['list'])

    def test_mismatched_name_and_uuid_cannot_delete(self):
        case = fixture.TagTests()
        result, api = case.invoke(case.base(state='absent', uuid=fixture.TAG, name='web'),
                                  [{'uuid': fixture.TAG, 'name': 'other'}])
        self.assertTrue(result['failed'])
        self.assertEqual([x[0] for x in api.calls], ['list'])
