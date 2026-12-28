# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import copy
import json
import uuid
from collections import Counter, namedtuple

import marshmallow as ma

from app.objects.c_planner import Planner
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject
from app.utility.depth_limit import check_depth


DEFAULT_OBJECTIVE_ID = '495a9828-cab1-44dd-a0ca-66e58177d8cc'
STEP_PLATFORMS = ('darwin', 'linux', 'windows')

Step = namedtuple('Step', 'step_id ability_id values position group', defaults=(None, None))


class StepValueSchema(ma.Schema):
    """A value that a profile sets for one of its steps: the name of a trait, and what its variable in the command is replaced with."""

    trait = ma.fields.String(required=True, validate=ma.validate.Length(min=1))
    value = ma.fields.Raw(required=True)

    @ma.post_load
    def value_to_text(self, data, **_):
        """After loading, make a text of the value in data, for example of a number.

        :raises marshmallow.ValidationError: the value is a list or an object
        """
        if isinstance(data['value'], (dict, list)):
            raise ma.ValidationError('A value must be a text or a number.', 'value')
        return dict(data, value=str(data['value']))


class StepMetadataSchema(ma.Schema):
    """What a step of a profile can have besides its ability: an id, a group, and values of its own for each platform."""

    class Meta:
        """Options for marshmallow: fields that this schema does not know are kept."""

        unknown = ma.INCLUDE

    step_id = ma.fields.String(validate=ma.validate.Length(min=1))
    group = ma.fields.String()
    executor_facts = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.List(ma.fields.Nested(StepValueSchema)))

    @ma.post_load
    def check_executor_facts(self, data, **_):
        """After loading, write the platforms in executor_facts in lower case and check them.

        :param data: the loaded metadata of a step, changed in place
        :return: the same data
        :raises marshmallow.ValidationError: a platform is unknown, or a platform or trait is there twice
        """
        if 'executor_facts' in data:
            by_platform = {}
            for name, values in data['executor_facts'].items():
                platform = name.lower()
                if platform not in STEP_PLATFORMS:
                    raise ma.ValidationError('Unknown system "%s", use one of: %s.' % (name, ', '.join(STEP_PLATFORMS)),
                                             'executor_facts')
                traits = [value['trait'] for value in values]
                if platform in by_platform or len(set(traits)) < len(traits):
                    raise ma.ValidationError('A step takes one value per trait for %s.' % platform, 'executor_facts')
                by_platform[platform] = values
            data['executor_facts'] = by_platform
        return data


class StepSchema(ma.Schema):
    """A step of a profile that is written as an object: the id of its ability, and metadata. StepField loads each such step with it."""

    class Meta:
        """Options for marshmallow: fields that this schema does not know are kept."""

        unknown = ma.INCLUDE

    ability_id = ma.fields.String(required=True, validate=ma.validate.Length(min=1))
    metadata = ma.fields.Nested(StepMetadataSchema)


STEP_SCHEMA = StepSchema()  # made once, because a profile can have many steps


class StepField(ma.fields.Raw):
    """A profile step: an ability id, or an object with an ability id and the values of this step."""

    def _deserialize(self, value, attr, data, **kwargs):
        """Read one step of a profile from a request or a file.

        :param value: an ability id, or a dictionary with an ability id and the values of the step, which is not changed
        :param attr: name of the field, from marshmallow
        :param data: the whole input, from marshmallow
        :param kwargs: other arguments from marshmallow
        :return: the id as text, or a checked copy of the dictionary
        :raises ValidationError: the step has a wrong value, too many levels, or something that JSON cannot hold
        """
        if not isinstance(value, dict):
            return ma.fields.String().deserialize(value, attr, data, **kwargs)
        check_depth(value)
        step = STEP_SCHEMA.load(copy.deepcopy(value))
        try:
            json.dumps(step)
        except TypeError as e:
            raise ma.ValidationError('A step can only hold what JSON can hold: %s.' % e)
        return step


class AdversarySchema(ma.Schema):
    """The fields of an adversary profile, in its file and in requests; loading them makes an Adversary. A profile with `phases` gets one list of steps."""

    class Meta:
        unknown = ma.EXCLUDE

    adversary_id = ma.fields.String()
    name = ma.fields.String()
    description = ma.fields.String()
    atomic_ordering = ma.fields.List(StepField(metadata=dict(
        description='An ability id, or an object with `ability_id` and `metadata`: `step_id` (unique in the profile), '
                    '`group` and `executor_facts` (platform to a list of `trait` and `value`).')))
    objective = ma.fields.String()
    tags = ma.fields.List(ma.fields.String(), allow_none=True)
    has_repeatable_abilities = ma.fields.Boolean(dump_only=True)
    plugin = ma.fields.String(load_default=None)

    @ma.pre_load
    def fix_id(self, adversary, **_):
        """Before loading, rename the field `id` of adversary, as files have it, to adversary_id."""
        if isinstance(adversary, dict) and 'id' in adversary:
            adversary['adversary_id'] = adversary.pop('id')
        return adversary

    @ma.pre_load
    def phase_to_atomic_ordering(self, adversary, **_):
        """
        Convert legacy adversary phases to atomic ordering
        """
        if not isinstance(adversary, dict) or 'phases' not in adversary:
            return adversary
        if 'atomic_ordering' in adversary:
            raise ma.ValidationError('atomic_ordering and phases cannot be used at the same time', 'phases', adversary)
        phases = adversary['phases']
        if not isinstance(phases, dict) or not all(isinstance(phase, (list, tuple)) for phase in phases.values()):
            raise ma.ValidationError('phases must be an object that has a list of ability ids for each phase', 'phases', adversary)
        steps = [step for phase in phases.values() for step in phase]
        try:
            self.validate_step_ids(self.fields['atomic_ordering'].deserialize(steps))
        except ma.ValidationError as e:  # refused by the name that was sent
            raise ma.ValidationError(e.messages, 'phases', adversary) from e
        adversary['atomic_ordering'] = steps
        del adversary['phases']
        return adversary

    @ma.pre_load
    def remove_properties(self, data, **_):
        """Before loading, take has_repeatable_abilities out of data, because the server works it out."""
        if isinstance(data, dict):
            data.pop('has_repeatable_abilities', None)
        return data

    @ma.post_dump
    def sort_tags(self, adversary, **_):
        """An adversary holds its tags as a set, which has another order after each start."""
        if adversary.get('tags'):
            adversary['tags'].sort(key=str)
        return adversary

    @ma.validates('atomic_ordering')
    def validate_step_ids(self, steps, **_):
        """Check that no step id is used twice in a profile.

        :param steps: the loaded steps, each an ability id or an object
        :raises marshmallow.ValidationError: names the ids that are used more than once
        """
        step_ids = [step['metadata']['step_id'] for step in steps
                    if isinstance(step, dict) and 'step_id' in step.get('metadata', {})]
        repeated = sorted(step_id for step_id, count in Counter(step_ids).items() if count > 1)
        if repeated:
            raise ma.ValidationError('These step ids are used more than once: %s.' % ', '.join(repeated))

    @ma.post_load
    def build_adversary(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Adversary(**data)


class Adversary(FirstClassObjectInterface, BaseObject):
    """An adversary profile: the steps, in order, from which a planner takes the commands of an operation, and the objective that it works towards.

    A step is an ability id, or a dictionary that also has metadata, such as values for this step only.
    """

    schema = AdversarySchema()

    @property
    def unique(self):
        return self.hash('%s' % self.adversary_id)

    def __init__(self, name='', adversary_id='', description='', atomic_ordering=(), objective='', tags=None, plugin=''):
        super().__init__()
        self.adversary_id = adversary_id if adversary_id else str(uuid.uuid4())
        self.name = name
        self.description = description
        self.atomic_ordering = atomic_ordering
        self.objective = objective or DEFAULT_OBJECTIVE_ID
        self.tags = set(tags) if tags else set()
        self.has_repeatable_abilities = False
        self.plugin = plugin

    @property
    def ability_ids(self) -> list[str]:
        """Ability id of every step, in profile order."""
        return [step['ability_id'] if isinstance(step, dict) else step for step in self.atomic_ordering]

    @property
    def has_step_objects(self) -> bool:
        """True if a step is a dictionary with its own metadata, not only an ability id. A planner has to support such steps."""
        return any(isinstance(step, dict) for step in self.atomic_ordering)

    @property
    def steps(self) -> list[Step]:
        """The steps to run, in profile order, as (step_id, ability_id, values per platform, position, group).

        An ability id that is listed as plain text has no step id and counts once, however often it is listed. A step
        object without a step id gets its position in the profile as step id.
        """
        given = set(step.get('metadata', {}).get('step_id') for step in self.atomic_ordering if isinstance(step, dict))
        steps, plain = [], set()
        for position, step in enumerate(self.atomic_ordering, start=1):
            if isinstance(step, dict):
                metadata = step.get('metadata', {})
                step_id = metadata.get('step_id') or '#%d' % position
                while 'step_id' not in metadata and step_id in given:
                    step_id = '#' + step_id
                steps.append(Step(step_id, step['ability_id'], metadata.get('executor_facts', {}), position, metadata.get('group')))
            elif step not in plain:
                plain.add(step)
                steps.append(Step(None, step, {}, position))
        return steps

    def start_error(self, planner: Planner) -> str | None:
        """Tell why this profile cannot be started with this planner; None if it can."""
        for position, step in enumerate(self.atomic_ordering, start=1):
            if isinstance(step, dict):
                unknown = (set(step) - set(STEP_SCHEMA.fields)) | \
                          (set(step.get('metadata', {})) - set(STEP_SCHEMA.fields['metadata'].schema.fields))
                if unknown:
                    return 'Step %d of the profile "%s" has fields that this version does not know: %s.' % (
                        position, self.name, ', '.join(sorted(map(str, unknown))))
        if self.has_step_objects and not planner.supports_steps:
            return 'The planner "%s" does not support steps with their own values, and the profile "%s" has such steps.' % (
                planner.name, self.name)

    def store(self, ram):
        existing = self.retrieve(ram['adversaries'], self.unique)
        if not existing:
            ram['adversaries'].append(self)
            return self.retrieve(ram['adversaries'], self.unique)
        existing.update('name', self.name)
        existing.update('description', self.description)
        existing.update('atomic_ordering', self.atomic_ordering)
        existing.update('objective', self.objective)
        existing.update('tags', self.tags)
        existing.update('has_repeatable_abilities', self.check_repeatable_abilities(ram['abilities']))
        existing.update('plugin', self.plugin)
        return existing

    def verify(self, log, abilities, objectives):
        """Log each ability and the objective that this profile names but that does not exist. Set the default objective if it has none, and has_repeatable_abilities.

        :param log: logger for the warnings
        :param abilities: all stored abilities
        :param objectives: all stored objectives
        """
        for ability_id in self.ability_ids:
            if not next((ability for ability in abilities if ability.ability_id == ability_id), None):
                log.warning('Ability referenced in adversary %s but not found: %s', self.adversary_id, ability_id)

        if not self.objective:
            self.objective = DEFAULT_OBJECTIVE_ID
        elif not next((objective for objective in objectives if objective.id == self.objective), None):
            log.warning('Objective referenced in adversary %s but not found: %s. Operations with this adversary will not '
                        'start.', self.adversary_id, self.objective)

        self.has_repeatable_abilities = self.check_repeatable_abilities(abilities)

    def has_ability(self, ability):
        """Whether a step of the profile uses the ability with this id; `ability` is the id, not an Ability."""
        return ability in self.ability_ids

    async def which_plugin(self):
        return self.plugin

    def check_repeatable_abilities(self, ability_list):
        """Whether a step of the profile uses a repeatable ability. The abilities are looked up by their ids in ability_list, a list of Ability objects."""
        return any(ab.repeatable for ab_id in self.ability_ids for ab in ability_list if ab.ability_id == ab_id)
