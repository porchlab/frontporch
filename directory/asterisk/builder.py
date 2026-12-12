from django.conf import settings
from directory.services import shortcut_destination_allowed
from .family_trunk import FamilyTrunk, provider_name
from .menus import external_caller_menu_shortcuts

from .domain import (
    AsteriskConfiguration,
    BlackoutWindow,
    ConferenceMember,
    ConferenceRoute,
    DialplanRule,
    DialShortcutRule,
    ExternalDialplanRule,
    InboundExternalCallerRule,
    InboundLandlineCallerRule,
    InboundLandlineShortcutRule,
    LandlineChildEndpoint,
    PublicInboundNumber,
    ParentPhoneEndpoint,
    SipEndpoint,
)
from .tts import (
    MENU_EXTENSION_TEXT,
    menu_shortcut_text,
    spoken_prompt,
    text_to_speech_settings,
)
from directory.models import (
    Child,
    ChildConnection,
    ChildBlackoutPeriod,
    ChildLandline,
    ChildLandlineDialShortcut,
    ConferenceGroup,
    Device,
    DialShortcut,
    ExternalContactPermission,
    ExternalNumberExtension,
    FamilyContact,
    FamilyVoipAccount,
    Parent,
    PublicPhoneNumber,
)


def build_asterisk_configuration():
    spoken_names_by_child_id = {
        child.pk: child.spoken_menu_name for child in Child.objects.all()
    }
    blackout_windows_by_child_id = {}
    for period in ChildBlackoutPeriod.objects.filter(is_active=True).select_related(
        "child__family"
    ).order_by(
        "child_id",
        "day_group",
        "start_time",
        "end_time",
        "id",
    ):
        blackout_windows_by_child_id.setdefault(period.child_id, []).extend(
            BlackoutWindow(
                time_range=time_range,
                days=days,
                timezone=period.child.family.timezone,
            )
            for time_range, days in period.asterisk_time_windows
        )

    endpoints = tuple(
        SipEndpoint(
            device_id=device.id,
            device_name=device.friendly_name,
            owner_type=device.owner_type,
            owner_id=device.owner.id,
            owner_display_name=device.owner_display_name,
            family_id=device.owning_family.id,
            extension=device.sip_extension,
            username=device.sip_username,
            secret=device.sip_secret,
            media_address=str(device.wireguard_peer.server_interface().ip) if device.wireguard_peer_id else "",
            child_id=device.assigned_child_id,
            blackout_windows=tuple(
                blackout_windows_by_child_id.get(device.assigned_child_id, ())
            ),
        )
        for device in Device.objects.filter(is_active=True)
        .select_related("assigned_child", "assigned_parent", "assigned_family", "wireguard_peer")
        .order_by("id")
        if not device.wireguard_peer_id or (
            device.wireguard_peer.is_active
            and device.wireguard_peer.family_id == device.owning_family.id
        )
    )
    endpoints_by_device_id = {endpoint.device_id: endpoint for endpoint in endpoints}
    sip_endpoints_by_extension = {}
    sip_endpoints_by_child_id = {}
    for endpoint in endpoints:
        sip_endpoints_by_extension.setdefault(endpoint.extension, []).append(endpoint)
        if endpoint.child_id:
            sip_endpoints_by_child_id.setdefault(endpoint.child_id, []).append(endpoint)

    landline_endpoints = tuple(
        LandlineChildEndpoint(
            child_landline_id=landline.id,
            owner_type="child",
            owner_id=landline.child_id,
            owner_display_name=str(landline.child),
            family_id=landline.child.family_id,
            extension=landline.dial_extension,
            normalized_number=landline.external_phone_number.normalized_number,
            child_id=landline.child_id,
            blackout_windows=tuple(
                blackout_windows_by_child_id.get(landline.child_id, ())
            ),
        )
        for landline in ChildLandline.objects.filter(is_active=True)
        .select_related("child", "child__family", "external_phone_number")
        .order_by("id")
    )
    landline_numbers = {landline.normalized_number for landline in landline_endpoints}
    landline_endpoints_by_id = {
        endpoint.child_landline_id: endpoint for endpoint in landline_endpoints
    }
    routable_endpoints = endpoints + landline_endpoints
    routable_endpoints_by_child_id = {}
    for endpoint in routable_endpoints:
        if endpoint.child_id:
            routable_endpoints_by_child_id.setdefault(endpoint.child_id, []).append(
                endpoint
            )
    preferred_inbound_endpoints_by_child_id = {}
    for child_id, child_endpoints in routable_endpoints_by_child_id.items():
        sip_targets = tuple(
            endpoint
            for endpoint in child_endpoints
            if isinstance(endpoint, SipEndpoint)
        )
        preferred_inbound_endpoints_by_child_id[child_id] = sip_targets or tuple(
            child_endpoints
        )

    conference_routes = []
    for group in (
        ConferenceGroup.objects.filter(
            is_active=True,
            calling_enabled=True,
            dial_extension__isnull=False,
        )
        .prefetch_related("members")
        .order_by("dial_extension", "id")
    ):
        children = tuple(group.members.order_by("family__name", "name", "id"))
        if len(children) < 2:
            continue
        members = []
        for child in children:
            child_endpoints = tuple(routable_endpoints_by_child_id.get(child.id, ()))
            members.append(
                ConferenceMember(
                    child_id=child.id,
                    display_name=str(child),
                    extensions=tuple(
                        sorted({endpoint.extension for endpoint in child_endpoints})
                    ),
                    endpoints=child_endpoints,
                )
            )
        conference_routes.append(
            ConferenceRoute(
                conference_group_id=group.id,
                name=group.name,
                dial_extension=group.dial_extension,
                ring_timeout_seconds=group.ring_timeout_seconds,
                members=tuple(members),
            )
        )
    conference_routes_by_id = {
        route.conference_group_id: route for route in conference_routes
    }

    approved_child_pairs = set(
        ChildConnection.objects.filter(is_active=True).values_list(
            "child_a_id", "child_b_id"
        )
    )

    parents = {
        parent.pk: parent
        for parent in Parent.objects.select_related("family").order_by("pk")
    }
    parent_phone_endpoints = tuple(
        ParentPhoneEndpoint(
            parent_id=parent.pk,
            owner_id=parent.pk,
            owner_display_name=str(parent),
            family_id=parent.family_id,
            extension=parent.dial_extension,
            normalized_number=parent.phone,
        )
        for parent in parents.values()
        if parent.rings_phone
    )
    calling_targets = (
        tuple(
            endpoint
            for endpoint in routable_endpoints
            if endpoint.owner_type != "parent"
            or parents[endpoint.owner_id].rings_frontporch
        )
        + parent_phone_endpoints
    )
    rules = []
    for source in endpoints:
        for target in calling_targets:
            if source == target:
                continue
            if _endpoints_may_call(source, target, approved_child_pairs):
                rules.append(
                    DialplanRule(source_endpoint=source, target_endpoint=target)
                )

    public_inbound_numbers = tuple(
        PublicInboundNumber(
            public_phone_number_id=number.id,
            normalized_number=number.normalized_number,
            label=number.label,
            family_id=number.assigned_family_id,
        )
        for number in PublicPhoneNumber.objects.filter(is_active=True).order_by(
            "normalized_number", "id"
        )
    )
    device_usernames = {endpoint.username for endpoint in endpoints}
    eligible_guardians = set(FamilyVoipAccount.forwarding_candidates().values_list("pk", flat=True))
    guardian_phones = {phone.parent_id: phone for phone in parent_phone_endpoints if phone.parent_id in eligible_guardians}
    family_trunks = tuple(
        FamilyTrunk.from_account(account, guardian_phones.get(account.forwarding_guardian_id))
        for account in FamilyVoipAccount.objects.filter(disconnected_at=None).order_by("pk")
        if provider_name(account.family_id, account.pk) not in device_usernames
    )
    # Negative keys distinguish provider accounts from legacy PublicPhoneNumber
    # rows in the permission builder and the generated restricted menu names.
    public_inbound_numbers += tuple(
        PublicInboundNumber(-trunk.account_id, trunk.public_number, "Family VoIP", trunk.family_id)
        for trunk in family_trunks if trunk.verified
    )
    public_inbound_numbers_by_family_id = {}
    shared_public_inbound_numbers = []
    for public_number in public_inbound_numbers:
        if public_number.family_id:
            public_inbound_numbers_by_family_id.setdefault(
                public_number.family_id,
                [],
            ).append(public_number)
        else:
            shared_public_inbound_numbers.append(public_number)

    external_extensions_by_number_id = {
        extension.external_phone_number_id: extension
        for extension in ExternalNumberExtension.objects.filter(is_active=True)
        .select_related("external_phone_number")
        .order_by("dial_extension", "id")
    }

    external_rules_by_key = {}
    family_contacts = tuple(
        FamilyContact.objects.select_related(
            "family", "external_phone_number"
        ).order_by(
            "family_id",
            "external_phone_number__normalized_number",
            "id",
        )
    )
    for contact in family_contacts:
        extension = external_extensions_by_number_id.get(
            contact.external_phone_number_id
        )
        if not extension:
            continue
        for source in endpoints:
            if source.family_id != contact.family_id or not source.child_id:
                continue
            external_rules_by_key[
                (
                    source.device_id,
                    extension.id,
                    extension.external_phone_number.normalized_number,
                )
            ] = ExternalDialplanRule(
                source_endpoint=source,
                external_number_extension_id=extension.id,
                dialed_extension=extension.dial_extension,
                normalized_number=extension.external_phone_number.normalized_number,
            )

    for permission in (
        ExternalContactPermission.objects.filter(approved_by__isnull=False)
        .select_related("child", "external_phone_number")
        .order_by("child_id", "external_phone_number__normalized_number", "id")
    ):
        sources = sip_endpoints_by_child_id.get(permission.child_id, ())
        extension = external_extensions_by_number_id.get(
            permission.external_phone_number_id
        )
        if not sources or not extension:
            continue
        for source in sources:
            external_rules_by_key.setdefault(
                (
                    source.device_id,
                    extension.id,
                    extension.external_phone_number.normalized_number,
                ),
                ExternalDialplanRule(
                    source_endpoint=source,
                    external_number_extension_id=extension.id,
                    dialed_extension=extension.dial_extension,
                    normalized_number=extension.external_phone_number.normalized_number,
                ),
            )
    external_rules = tuple(
        sorted(
            external_rules_by_key.values(),
            key=lambda rule: (
                rule.source_endpoint.device_id,
                rule.dialed_extension,
                rule.normalized_number,
            ),
        )
    )

    inbound_rule_candidates = []
    for contact in family_contacts:
        if contact.external_phone_number.normalized_number in landline_numbers:
            continue
        public_numbers = tuple(
            public_inbound_numbers_by_family_id.get(contact.family_id, ())
        ) + tuple(shared_public_inbound_numbers)
        if not public_numbers:
            continue
        for endpoints_for_child in routable_endpoints_by_child_id.values():
            for target in endpoints_for_child:
                if target.family_id != contact.family_id:
                    continue
                for public_number in public_numbers:
                    inbound_rule_candidates.append(
                        InboundExternalCallerRule(
                            public_phone_number_id=public_number.public_phone_number_id,
                            caller_normalized_number=(
                                contact.external_phone_number.normalized_number
                            ),
                            target_endpoint=target,
                            target_child_name=spoken_names_by_child_id[target.child_id],
                        )
                    )

    for permission in (
        ExternalContactPermission.objects.filter(approved_by__isnull=False)
        .select_related("child", "child__family", "external_phone_number")
        .order_by(
            "child__family_id",
            "external_phone_number__normalized_number",
            "child_id",
            "id",
        )
    ):
        if permission.external_phone_number.normalized_number in landline_numbers:
            continue
        targets = routable_endpoints_by_child_id.get(permission.child_id, ())
        public_numbers = tuple(
            public_inbound_numbers_by_family_id.get(
                permission.child.family_id,
                (),
            )
        ) + tuple(shared_public_inbound_numbers)
        if not targets or not public_numbers:
            continue
        for public_number in public_numbers:
            for target in targets:
                inbound_rule_candidates.append(
                    InboundExternalCallerRule(
                        public_phone_number_id=public_number.public_phone_number_id,
                        caller_normalized_number=(
                            permission.external_phone_number.normalized_number
                        ),
                        target_endpoint=target,
                        target_child_name=spoken_names_by_child_id[target.child_id],
                    )
                )

    for parent in (
        Parent.objects.exclude(phone="")
        .select_related("family")
        .order_by("family_id", "phone", "id")
    ):
        targets = tuple(
            target
            for endpoints in routable_endpoints_by_child_id.values()
            for target in endpoints
            if target.family_id == parent.family_id
        )
        public_numbers = tuple(
            public_inbound_numbers_by_family_id.get(
                parent.family_id,
                (),
            )
        ) + tuple(shared_public_inbound_numbers)
        if not targets or not public_numbers:
            continue
        for public_number in public_numbers:
            for target in targets:
                inbound_rule_candidates.append(
                    InboundExternalCallerRule(
                        public_phone_number_id=public_number.public_phone_number_id,
                        caller_normalized_number=parent.phone,
                        target_endpoint=target,
                        target_child_name=spoken_names_by_child_id[target.child_id],
                    )
                )

    inbound_rules_by_key = {}
    for rule in inbound_rule_candidates:
        inbound_rules_by_key[
            (
                rule.public_phone_number_id,
                rule.caller_normalized_number,
                _endpoint_sort_identity(rule.target_endpoint),
            )
        ] = rule

    inbound_external_caller_rules = tuple(
        sorted(
            inbound_rules_by_key.values(),
            key=lambda rule: (
                rule.public_phone_number_id,
                rule.caller_normalized_number,
                rule.target_endpoint.extension,
                _endpoint_sort_identity(rule.target_endpoint),
            ),
        )
    )

    inbound_landline_rule_candidates = []
    for caller in landline_endpoints:
        public_numbers = tuple(
            public_inbound_numbers_by_family_id.get(
                caller.family_id,
                (),
            )
        ) + tuple(shared_public_inbound_numbers)
        if not public_numbers:
            continue
        for public_number in public_numbers:
            for (
                child_id,
                child_targets,
            ) in preferred_inbound_endpoints_by_child_id.items():
                if caller.child_id == child_id:
                    continue
                for target in child_targets:
                    if _endpoints_may_call(caller, target, approved_child_pairs):
                        inbound_landline_rule_candidates.append(
                            InboundLandlineCallerRule(
                                public_phone_number_id=public_number.public_phone_number_id,
                                caller_endpoint=caller,
                                target_endpoint=target,
                            )
                        )
    inbound_landline_caller_rules = tuple(
        sorted(
            inbound_landline_rule_candidates,
            key=lambda rule: (
                rule.public_phone_number_id,
                rule.caller_endpoint.extension,
                rule.target_endpoint.extension,
                getattr(rule.target_endpoint, "device_id", 0),
                getattr(rule.target_endpoint, "child_landline_id", 0),
            ),
        )
    )

    authorized_inbound_children_by_source_and_number = {}
    for rule in inbound_landline_caller_rules:
        authorized_inbound_children_by_source_and_number.setdefault(
            (
                rule.caller_endpoint.child_landline_id,
                rule.public_phone_number_id,
            ),
            set(),
        ).add(rule.target_endpoint.child_id)

    inbound_landline_shortcut_rules = []
    for shortcut in (
        ChildLandlineDialShortcut.objects.filter(
            is_active=True,
            digits__in=("1", "2", "3", "4", "5", "6", "7", "8", "9"),
        )
        .select_related("source_landline", "target_child", "approved_by")
        .order_by("source_landline_id", "digits", "target_child_id", "id")
    ):
        caller = landline_endpoints_by_id.get(shortcut.source_landline_id)
        if not caller:
            continue
        if shortcut.approved_by.family_id != caller.family_id:
            continue
        targets = preferred_inbound_endpoints_by_child_id.get(
            shortcut.target_child_id,
            (),
        )
        if not targets:
            continue
        for (
            (
                source_landline_id,
                public_phone_number_id,
            ),
            authorized_child_ids,
        ) in authorized_inbound_children_by_source_and_number.items():
            if source_landline_id != shortcut.source_landline_id:
                continue
            if shortcut.target_child_id not in authorized_child_ids:
                continue
            inbound_landline_shortcut_rules.extend(
                InboundLandlineShortcutRule(
                    public_phone_number_id=public_phone_number_id,
                    caller_endpoint=caller,
                    digits=shortcut.digits,
                    target_endpoint=target,
                    target_child_name=shortcut.target_child.spoken_menu_name,
                )
                for target in targets
            )
    inbound_landline_shortcut_rules = tuple(
        sorted(
            inbound_landline_shortcut_rules,
            key=lambda rule: (
                rule.public_phone_number_id,
                rule.caller_endpoint.extension,
                rule.digits,
                rule.target_endpoint.extension,
                _endpoint_sort_identity(rule.target_endpoint),
            ),
        )
    )

    tts_settings = text_to_speech_settings()
    menu_keys = {
        key
        for key, child_ids in authorized_inbound_children_by_source_and_number.items()
        if len(child_ids) > 1
    }
    prompt_texts = set()
    if menu_keys:
        prompt_texts.add(MENU_EXTENSION_TEXT)
    shortcut_prompt_texts = {
        menu_shortcut_text(rule.digits, rule.target_child_name)
        for rule in inbound_landline_shortcut_rules
        if (
            rule.caller_endpoint.child_landline_id,
            rule.public_phone_number_id,
        )
        in menu_keys
    }
    prompt_texts.update(shortcut_prompt_texts)
    external_caller_groups = {}
    for rule in inbound_external_caller_rules:
        external_caller_groups.setdefault(
            (rule.public_phone_number_id, rule.caller_normalized_number), []
        ).append(rule)
    for caller_rules in external_caller_groups.values():
        if len({rule.target_endpoint.extension for rule in caller_rules}) <= 1:
            continue
        prompt_texts.add(MENU_EXTENSION_TEXT)
        for digits, menu_rules in external_caller_menu_shortcuts(caller_rules).items():
            prompt_texts.add(menu_shortcut_text(digits, menu_rules[0].target_child_name))
    spoken_prompts = tuple(
        sorted(
            (spoken_prompt(text, tts_settings) for text in prompt_texts),
            key=lambda prompt: prompt.cache_key,
        )
    )

    shortcut_rules = []
    for shortcut in (
        DialShortcut.objects.filter(is_active=True, approved_by__isnull=False)
        .select_related(
            "source_child__family",
            "child_target__family",
            "source_device__assigned_child__family",
            "source_device__assigned_parent__family",
            "source_device__assigned_family",
            "approved_by",
            "internal_target_device",
            "external_target_extension",
            "external_target_extension__external_phone_number",
            "parent_target",
            "child_landline_target",
            "conference_group_target",
        )
        .order_by("source_child_id", "source_device_id", "digits", "id")
    ):
        if not shortcut_destination_allowed(shortcut):
            continue
        if shortcut.source_child_id:
            sources = sip_endpoints_by_child_id.get(shortcut.source_child_id, ())
        else:
            device_source = endpoints_by_device_id.get(shortcut.source_device_id)
            sources = (device_source,) if device_source else ()
        for source in sources:
            if shortcut.child_target_id:
                shortcut_rules.extend(
                    DialShortcutRule(
                        source_endpoint=source,
                        digits=shortcut.digits,
                        target_endpoint=target,
                    )
                    for target in sip_endpoints_by_child_id.get(
                        shortcut.child_target_id, ()
                    )
                    if target != source
                )
            elif (
                shortcut.internal_target_device_id
                and shortcut.internal_target_device.assigned_parent_id
            ):
                parent = shortcut.internal_target_device.assigned_parent
                if any(
                    rule.source_endpoint == source
                    and rule.dialed_extension == parent.dial_extension
                    for rule in rules
                ):
                    shortcut_rules.append(
                        DialShortcutRule(
                            source_endpoint=source,
                            digits=shortcut.digits,
                            target_extension=parent.dial_extension,
                        )
                    )
            elif shortcut.internal_target_device_id:
                target = endpoints_by_device_id.get(shortcut.internal_target_device_id)
                if not target:
                    continue
                shared_targets = (
                    endpoint
                    for endpoint in sip_endpoints_by_extension.get(target.extension, ())
                    if endpoint != source
                    and endpoint.owner_type == target.owner_type
                    and endpoint.owner_id == target.owner_id
                )
                shortcut_rules.extend(
                    DialShortcutRule(
                        source_endpoint=source,
                        digits=shortcut.digits,
                        target_endpoint=shared_target,
                    )
                    for shared_target in shared_targets
                )
            elif (
                shortcut.external_target_extension_id
                and shortcut.external_target_extension.is_active
            ):
                shortcut_rules.append(
                    DialShortcutRule(
                        source_endpoint=source,
                        digits=shortcut.digits,
                        external_number_extension_id=shortcut.external_target_extension_id,
                        normalized_number=(
                            shortcut.external_target_extension.external_phone_number.normalized_number
                        ),
                    )
                )
            elif shortcut.parent_target_id:
                extension = shortcut.parent_target.dial_extension
                if any(
                    rule.source_endpoint == source and rule.dialed_extension == extension
                    for rule in rules
                ):
                    shortcut_rules.append(
                        DialShortcutRule(
                            source_endpoint=source,
                            digits=shortcut.digits,
                            target_extension=extension,
                        )
                    )
            elif shortcut.child_landline_target_id:
                target = landline_endpoints_by_id.get(shortcut.child_landline_target_id)
                if not target:
                    continue
                shortcut_rules.append(
                    DialShortcutRule(
                        source_endpoint=source,
                        digits=shortcut.digits,
                        target_endpoint=target,
                    )
                )
            elif shortcut.conference_group_target_id:
                conference_route = conference_routes_by_id.get(
                    shortcut.conference_group_target_id
                )
                if not conference_route or not conference_route.member_for_child(
                    source.child_id
                ):
                    continue
                shortcut_rules.append(
                    DialShortcutRule(
                        source_endpoint=source,
                        digits=shortcut.digits,
                        conference_route=conference_route,
                    )
                )

    return AsteriskConfiguration(
        call_contact_names={
            (contact.family_id, contact.external_phone_number.normalized_number): contact.label
            for contact in FamilyContact.objects.select_related("external_phone_number")
        },
        endpoints=endpoints,
        family_trunks=family_trunks,
        landline_endpoints=landline_endpoints,
        outbound_caller_id=settings.ASTERISK_OUTBOUND_CALLER_ID,
        public_inbound_numbers=public_inbound_numbers,
        external_dialplan_rules=external_rules,
        inbound_external_caller_rules=inbound_external_caller_rules,
        inbound_landline_caller_rules=inbound_landline_caller_rules,
        inbound_landline_shortcut_rules=inbound_landline_shortcut_rules,
        spoken_prompts=spoken_prompts,
        text_to_speech_settings=tts_settings,
        shortcut_rules=tuple(shortcut_rules),
        conference_routes=tuple(conference_routes),
        dialplan_rules=tuple(
            sorted(
                rules,
                key=lambda rule: (
                    rule.source_endpoint.device_id,
                    rule.target_endpoint.extension,
                    _endpoint_sort_identity(rule.target_endpoint),
                ),
            )
        ),
    )


def _endpoints_may_call(source, target, approved_child_pairs):
    if source.family_id == target.family_id:
        return True
    if not source.child_id or not target.child_id:
        return False
    return tuple(sorted((source.child_id, target.child_id))) in approved_child_pairs


def _endpoint_sort_identity(endpoint):
    if hasattr(endpoint, "device_id"):
        return ("sip", endpoint.device_id)
    if hasattr(endpoint, "parent_id"):
        return ("parent", endpoint.parent_id)
    return ("landline", endpoint.child_landline_id)
