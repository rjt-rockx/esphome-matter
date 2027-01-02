from collections import Counter, defaultdict
from dataclasses import dataclass, field
import logging

from esphome import automation
import esphome.codegen as cg
from esphome.components.binary_sensor import BinarySensor
from esphome.components.esp32 import add_idf_sdkconfig_option
from esphome.config import Config
import esphome.config_validation as cv
from esphome.const import CONF_ID, CONF_LIGHT_ID, CONF_NAME, CONF_TRIGGER_ID
from esphome.core import CORE, ID
from esphome.types import ConfigType

from .actions import (
    get_attribute_from_config,
    get_command_from_config,
    get_event_from_config,
)
from .const import *
from .data_model.attributes import (
    Attribute,
    SensorAttribute,
    attribute_value_type,
    cluster_attribute_setter,
)
from .data_model.clusters import CLUSTERS, CLUSTERS_BY_CONF_KEY, Cluster, Feature
from .data_model.conformance import (
    ConformanceDisposition,
    ConformanceError,
    resolve_feature_requirements,
)
from .data_model.device_types import (
    COVER_FEATURES,
    DEVICE_TYPES,
    DEVICE_TYPES_BY_CONF_KEY,
    DEVICE_TYPES_BY_ID,
    ESP_MATTER_DEFAULT_FEATURES,
    DeviceType,
)
from .data_model.events import Event
from .data_model.fixed_attributes import FIXED_ATTRIBUTES, fixed_attribute_to_cpp
from .types import MatterAttributeTrigger, MatterEndpointRef
from .util import iter_matter_actions, maybe_empty, snake_case

_LOGGER = logging.getLogger(__name__)

# Presses that a button counts. esp-matter defaults to 2, which can't tell a triple press.
MULTI_PRESS_MAX = 3


def _on_attribute_schema():
    options = {}
    for cluster in CLUSTERS:
        attributes = {}
        for attribute in cluster.attributes:
            if not attribute.server:
                continue
            if attribute.name is None:
                continue
            value_type = attribute_value_type(attribute)
            trigger_schema = {}
            if value_type is not None:
                trigger_schema[cv.GenerateID(CONF_TRIGGER_ID)] = cv.declare_id(
                    MatterAttributeTrigger.template(value_type)
                )
            attribute_key = snake_case(attribute.name)
            automation_schema = automation.validate_automation(trigger_schema)
            attributes[cv.Optional(attribute_key)] = automation_schema
            options[cv.Optional(f"{cluster.conf_key}.{attribute_key}")] = (
                automation_schema
            )
        if attributes:
            options[cv.Optional(cluster.conf_key)] = cv.Schema(attributes)
    return cv.Schema(options)


def _validate_on_attribute_forms(config):
    configured = config.get(CONF_ON_ATTRIBUTE, {})
    for cluster in CLUSTERS:
        cluster_key = cluster.conf_key
        nested = configured.get(cluster_key, {})
        for attribute in cluster.attributes:
            if not attribute.server:
                continue
            if attribute.name is None:
                continue
            attribute_key = snake_case(attribute.name)
            short_key = f"{cluster_key}.{attribute_key}"
            if attribute_key in nested and short_key in configured:
                raise cv.Invalid(
                    f"Matter attribute {short_key} cannot be configured in both "
                    "nested and short form"
                )
    return config


ENDPOINT_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(MatterEndpointRef),
            cv.Optional(CONF_CLUSTERS, default=dict): {
                cluster.schema_key: maybe_empty(cluster.schema())
                for cluster in CLUSTERS
            },
            # TODO: move on_attribute to clusters
            cv.Optional(CONF_ON_ATTRIBUTE): _on_attribute_schema(),
        }
        | {device_type.schema_key: device_type.schema() for device_type in DEVICE_TYPES}
    ),
    _validate_on_attribute_forms,
)


@dataclass
class _ClusterConfig:
    # Whether or not the cluster is already created by a device type config.
    created: bool = False
    # Keys are feature names.
    enabled_features: dict[str, bool] = field(default_factory=dict)


class Endpoint:
    def __init__(self, endpoint_id: int, config: dict):
        self._endpoint_id = endpoint_id
        self._config = config
        self.usages: list[tuple[Cluster, Attribute | Event]] = []
        self.client_cluster_ids: set[int] = set()
        self.enabled_sdkconfig_options: set[str] = set()
        self.global_includes: set[str] = set()
        self._cluster_configs: defaultdict[str, _ClusterConfig] = defaultdict(
            _ClusterConfig
        )
        self._device_types: list[DeviceType] = []
        # Set by set_endpoint_tags()
        self.label: str | None = None
        self.number: int | None = None
        self._light_variables = {}
        self._cover_variables = {}
        self._fan_variables = {}
        self._climate_variables = {}

    @property
    def device_type_keys(self) -> list[str]:
        return [key for key in self._config if key in DEVICE_TYPES_BY_CONF_KEY]

    @property
    def entity_ids(self) -> list[ID]:
        """The ESPHome entities that are bound to the device types."""
        return [
            value
            for key in self.device_type_keys
            for conf_key, value in self._config[key].items()
            if isinstance(value, ID) and conf_key != CONF_ID
        ]

    @property
    def endpoint_id(self) -> int:
        return self._endpoint_id

    @property
    def config(self) -> dict:
        return self._config

    def _has_climate(self) -> bool:
        return CONF_CLIMATE_ID in self._config.get("thermostat", {})

    def register_usage(self, cluster: Cluster, usage: Attribute | Event) -> None:
        self.usages.append((cluster, usage))

    def _fixed_attributes(self, cluster: Cluster) -> dict:
        """The `fixed_attributes` of a cluster, from both `clusters:` and the device types."""
        known = FIXED_ATTRIBUTES.get(cluster.conf_key, {})
        configs = [self._config[CONF_CLUSTERS].get(cluster.conf_key)]
        configs.extend(
            device_config
            for config_key, device_config in self._config.items()
            if config_key in DEVICE_TYPES_BY_CONF_KEY
        )
        values = {}
        for config in configs:
            for name, value in (config or {}).get(CONF_FIXED_ATTRIBUTES, {}).items():
                if name not in known:
                    continue
                if values.setdefault(name, value) != value:
                    raise cv.Invalid(
                        f"Matter endpoint {self._endpoint_id} has different "
                        f"values for the fixed attribute {cluster.conf_key}.{name}"
                    )
        return values

    def _cluster_state(self, cluster: Cluster):
        enabled_codes = set()
        cluster_present = False
        device_features = []

        explicit_cluster_config = self._config[CONF_CLUSTERS].get(cluster.conf_key)
        if explicit_cluster_config is not None:
            cluster_present = True
            for feature_name in explicit_cluster_config.get(CONF_WITH_FEATURES, ()):
                feature = cluster.get_feature(feature_name)
                if feature is not None:
                    enabled_codes.add(feature.code)

        for config_key, device_config in self._config.items():
            device_type = DEVICE_TYPES_BY_CONF_KEY.get(config_key)
            if device_type is None:
                continue
            for device_cluster in device_type.server_clusters:
                if device_cluster.id != cluster.id:
                    continue
                cluster_present |= device_cluster.required
                device_features.extend(device_cluster.features)
            for feature_name in (
                *device_config.get(CONF_WITH_FEATURES, ()),
                *ESP_MATTER_DEFAULT_FEATURES.get(config_key, ()),
                *(COVER_FEATURES if CONF_COVER_ID in device_config else ()),
            ):
                feature = cluster.get_feature(feature_name)
                if feature is not None:
                    enabled_codes.add(feature.code)
            # Some sensors enable features too, see _register_sensor_attribute().
            for sensor_attribute in device_type.sensor_attributes:
                if (
                    sensor_attribute.cluster.id == cluster.id
                    and sensor_attribute.conf_key in device_config
                ):
                    enabled_codes.update(
                        cluster.get_feature(feature_name).code
                        for feature_name in sensor_attribute.features
                    )

        # A mandatory feature can make another conditional feature mandatory, so
        # evaluate the composed cluster/device-type conformance to a fixed point.
        changed = True
        while changed:
            changed = False
            for feature in device_features:
                if feature.conformance is None or feature.code in enabled_codes:
                    continue
                if (
                    feature.conformance.disposition(enabled_codes)
                    is ConformanceDisposition.MANDATORY
                ):
                    enabled_codes.add(feature.code)
                    changed = True

        disallowed_codes = {
            feature.code
            for feature in device_features
            if feature.conformance is not None
            and feature.conformance.disposition(enabled_codes)
            is ConformanceDisposition.DISALLOWED
        }

        return cluster_present, enabled_codes, disallowed_codes

    def resolve(self) -> None:
        usages_by_cluster = defaultdict(list)
        clusters_by_id = {}
        for cluster, usage in self.usages:
            clusters_by_id[cluster.id] = cluster
            if usage.conformance is not None:
                usages_by_cluster[cluster.id].append(usage)

        for cluster_key in self._config[CONF_CLUSTERS]:
            cluster = CLUSTERS_BY_CONF_KEY[cluster_key]
            clusters_by_id[cluster.id] = cluster

        for config_key, device_config in self._config.items():
            device_type = DEVICE_TYPES_BY_CONF_KEY.get(config_key)
            if device_type is None:
                continue
            configured_features = device_config.get(CONF_WITH_FEATURES, ())
            for cluster in device_type.server_clusters:
                if (
                    cluster.required
                    or any(
                        cluster.get_feature(feature_name) is not None
                        for feature_name in configured_features
                    )
                    or self._fixed_attributes(cluster)
                ):
                    clusters_by_id[cluster.id] = cluster

        for cluster_id, cluster in clusters_by_id.items():
            usages = usages_by_cluster[cluster_id]
            cluster_present, enabled_codes, disallowed_codes = self._cluster_state(
                cluster
            )
            if not cluster_present:
                usage_names = ", ".join(
                    [usage.name for usage in usages]
                    + list(self._fixed_attributes(cluster))
                )
                raise cv.Invalid(
                    f"Matter endpoint {self._endpoint_id} does not contain the "
                    f"'{cluster.name}' cluster required by: {usage_names}"
                )

            # A fixed attribute enables the feature that it belongs to.
            for attribute in self._fixed_attributes(cluster):
                if FIXED_ATTRIBUTES[cluster.conf_key][attribute].feature is not None:
                    usages.append(cluster.get_attribute(attribute))

            feature_conformance = {
                feature.code: feature.conformance for feature in cluster.features
            }
            try:
                inferred_codes = resolve_feature_requirements(
                    [usage.conformance for usage in usages],
                    feature_conformance,
                    enabled_codes,
                )
            except ConformanceError as err:
                usage_names = ", ".join(usage.name for usage in usages)
                raise cv.Invalid(
                    f"Cannot resolve features for endpoint {self._endpoint_id} "
                    f"from {usage_names}: {err}"
                ) from err

            invalid_codes = (enabled_codes | inferred_codes) & disallowed_codes
            if invalid_codes:
                names = ", ".join(
                    cluster.get_feature(code).conf_key for code in sorted(invalid_codes)
                )
                raise cv.Invalid(
                    f"Matter elements on endpoint {self._endpoint_id} require "
                    f"features disallowed by its device type: {names}"
                )

            resulting_codes = enabled_codes | inferred_codes
            choices = defaultdict(list)
            for feature in cluster.features:
                if feature.conformance is not None and feature.conformance.choice:
                    choices[feature.conformance.choice].append(feature)
            for choice, features in choices.items():
                selected = [
                    feature.conf_key
                    for feature in features
                    if feature.code in resulting_codes
                ]
                if choice.max is not None and len(selected) > choice.max:
                    raise cv.Invalid(
                        f"Matter endpoint {self._endpoint_id} selects conflicting "
                        f"features for cluster '{cluster.name}': {', '.join(selected)}"
                    )
                # A bound climate decides between heating and cooling at boot.
                if cluster.conf_key == "thermostat" and self._has_climate():
                    continue
                if len(selected) < choice.min and any(
                    feature.conformance.choice_applies(resulting_codes)
                    for feature in features
                ):
                    quantity = "exactly" if choice.min == choice.max else "at least"
                    names = ", ".join(feature.conf_key for feature in features)
                    raise cv.Invalid(
                        f"Matter endpoint {self._endpoint_id} needs {quantity} "
                        f"{choice.min} of these features for the '{cluster.name}' "
                        f"cluster: {names}. Add it to `{CONF_WITH_FEATURES}`."
                    )

            # PINs, users and credentials aren't implemented, and neither are
            # the other features, so a bound lock must not advertise any.
            if (
                resulting_codes
                and cluster.conf_key == "door_lock"
                and CONF_LOCK_ID in self._config.get("door_lock", {})
            ):
                names = ", ".join(
                    cluster.get_feature(code).conf_key
                    for code in sorted(resulting_codes)
                )
                raise cv.Invalid(
                    f"Matter endpoint {self._endpoint_id} binds a lock, which doesn't "
                    f"support these features of the door lock cluster: {names}"
                )

            cluster_config = self._cluster_configs[cluster.conf_key]
            for code in inferred_codes:
                cluster_config.enabled_features[cluster.get_feature(code).name] = True

    async def register(self, var):
        """Registers an endpoint using the register_endpoint function in matter_component.h.

        Using ESPHome codegen, a function is built and registered that adds device types and clusters to an endpoint.
        These functions are called just before Matter is started.

        Sadly, device type and cluster creation is quite complicated and not easily generalizable for all device types.
        For example, most optional clusters must be created after the device type has been created. However, the
        Electrical Sensor is an exception to this rule. The matter spec defines that this device type must have at least
        one of the "ElectricalEnergyMeasurement" or "ElectricalPowerMeasurement" clusters. esp-matter enforces this
        by adding a "with_clusters" argument to the electrical_sensor config.

        Cluster creation also often requires a custom config to be created successfully. This config is either passed
        directly to the create function of the cluster or to the device type config if the cluster is mandatory.

        Because of all of these complications, the endpoint creation process is a bit of a mess now. The mandatory
        clusters of a device type are always created by esp-matter (except for the binding cluster...).
        The same is true for cluster attributes. Mandatory attributes are always created, some optional attributes are
        created through config options, and some are created after the cluster.
        This whole process could have easily been made more generalizable by esp-matter, but they decided not to...

        In the future I might bypass esp-matter entirely for endpoint creation and use connectedhomeip directly.
        However, this also brings challenges and isn't entirely generalizable either. For example, the concentration
        measurement clusters use a different namespace naming than most other clusters.
        """

        # Collect the complete endpoint structure before emitting its build callback.
        for conf_key, device_config in self._config.items():
            device_type = DEVICE_TYPES_BY_CONF_KEY.get(conf_key)
            if device_type:
                await self._configure_device_type(var, device_type, device_config)

        for cluster_key, config in self._config[CONF_CLUSTERS].items():
            cluster = CLUSTERS_BY_CONF_KEY[cluster_key]
            self.enabled_sdkconfig_options.add(cluster.sdkconfig_option)
            cluster_config = self._cluster_configs[cluster.conf_key]
            for configured_feature in config.get(CONF_WITH_FEATURES, ()):
                if feature := cluster.get_feature(configured_feature):
                    cluster_config.enabled_features[feature.name] = True

        # A client cluster needs the binding cluster to know which nodes to send commands to.
        if self.client_cluster_ids:
            self._cluster_configs["binding"].created |= False

        await self._register_attribute_automations(var)

        build_fn = cg.RawExpression(self._make_build_callback())
        cg.add(var.register_endpoint(self._endpoint_id, build_fn))

    async def _register_attribute_automations(self, var):
        configured_clusters = self._config.get(CONF_ON_ATTRIBUTE, {})
        for cluster in CLUSTERS:
            cluster_key = cluster.conf_key
            cluster_config = configured_clusters.get(cluster_key, {})
            for attribute in cluster.attributes:
                if not attribute.server:
                    continue
                if attribute.name is None:
                    continue
                value_type = attribute_value_type(attribute)
                if value_type is None:
                    continue
                attribute_key = snake_case(attribute.name)
                configurations = [
                    *cluster_config.get(attribute_key, []),
                    *configured_clusters.get(f"{cluster_key}.{attribute_key}", []),
                ]
                for conf in configurations:
                    trigger = cg.new_Pvariable(
                        conf[CONF_TRIGGER_ID],
                        var,
                        self._endpoint_id,
                        cluster.id,
                        attribute.id,
                    )
                    cg.add(var.register_attribute_trigger(trigger))
                    await automation.build_automation(
                        trigger, [(value_type, "value")], conf
                    )

    async def _configure_device_type(
        self, var, device_type: DeviceType, device_config: dict
    ):
        """Collect the endpoint structure and register its runtime entity mappings."""
        self._device_types.append(device_type)

        for cluster in device_type.server_clusters:
            # Enable all clusters and not only the enabled ones because esp_matter doesn't correctly guard endpoint compilation...
            self.enabled_sdkconfig_options.add(cluster.sdkconfig_option)
            if cluster.required:
                self._cluster_configs[cluster.conf_key].created = True
                if cluster.conf_key == "binding":
                    # esp_matter doesn't create the binding cluster when adding a device type to an endpoint, even when
                    # the device type requires it so it must always be forcibly created when a device type needs it.
                    self._cluster_configs[cluster.conf_key].created = False

        # Register sensor attributes
        for sensor_attr in device_type.sensor_attributes:
            if sensor_id := device_config.get(sensor_attr.conf_key):
                await self._register_sensor_attribute(var, sensor_id, sensor_attr)

        # Register ESPHome entities
        if CONF_LIGHT_ID in device_config:
            light_ = await cg.get_variable(device_config[CONF_LIGHT_ID])
            self._light_variables[device_type.name] = light_
            cg.add(var.register_light(light_, self._endpoint_id))
        if CONF_FAN_ID in device_config:
            fan_ = await cg.get_variable(device_config[CONF_FAN_ID])
            self._fan_variables[device_type.name] = fan_
            cg.add_define("USE_MATTER_FAN")
            self.global_includes.add(
                '#include "esphome/components/matter/entities/fans.h"'
            )
            cg.add(var.register_fan(fan_, self._endpoint_id))
        if CONF_LOCK_ID in device_config:
            lock_ = await cg.get_variable(device_config[CONF_LOCK_ID])
            cg.add(var.register_lock(lock_, self._endpoint_id))
        if CONF_SWITCH_ID in device_config:
            switch_ = await cg.get_variable(device_config[CONF_SWITCH_ID])
            cg.add(var.register_switch(switch_, self._endpoint_id))
        if CONF_BINARY_SENSOR_ID in device_config:
            button = await cg.get_variable(device_config[CONF_BINARY_SENSOR_ID])
            cg.add(
                var.register_generic_switch(button, self._endpoint_id, MULTI_PRESS_MAX)
            )

        if CONF_CLIMATE_ID in device_config:
            climate_ = await cg.get_variable(device_config[CONF_CLIMATE_ID])
            self._climate_variables[device_type.name] = climate_
            cg.add(var.register_climate(climate_, self._endpoint_id))

        # The cover mapping is created by the build callback, see _make_device_type_lines().
        cover_features = ()
        if CONF_COVER_ID in device_config:
            cover_features = COVER_FEATURES
            cover_ = await cg.get_variable(device_config[CONF_COVER_ID])
            self._cover_variables[device_type.name] = cover_

        # Register extra features
        for enabled_feature in (
            *device_config.get(CONF_WITH_FEATURES, ()),
            *cover_features,
        ):
            for cluster in device_type.server_clusters:
                if feature := cluster.get_feature(enabled_feature):
                    cluster_config = self._cluster_configs[cluster.conf_key]
                    cluster_config.enabled_features[feature.name] = True

    def _make_fixed_attribute_lines(
        self, cluster: Cluster, config_var: str, feature: str | None = None
    ):
        """Lines that set the fixed attributes in the config of a feature, or of the cluster itself."""
        return [
            f"{config_var}.{name} = {fixed_attribute_to_cpp(cluster.get_attribute(name), value)};"
            for name, value in self._fixed_attributes(cluster).items()
            if FIXED_ATTRIBUTES[cluster.conf_key][name].feature == feature
        ]

    def _make_add_feature_lines(
        self, cluster: Cluster, feature: Feature, cluster_var: str
    ):
        """Lines that add a feature to an already created cluster."""
        feature_ns = f"esp_matter::cluster::{cluster.espm_namespace}::feature::{feature.namespace}"
        attribute_lines = self._make_fixed_attribute_lines(
            cluster, "feature_config", feature.name
        )
        if not attribute_lines:
            return [
                f"if (esphome::matter::add_feature({cluster_var}, {feature_ns}::add) != ESP_OK)",
                "  return false;",
            ]
        return [
            "{",
            f"{feature_ns}::config_t feature_config{{}};",
            "esphome::matter::keep_state_after_restart(feature_config);",
            *attribute_lines,
            f"if ({feature_ns}::add({cluster_var}, &feature_config) != ESP_OK)",
            "  return false;",
            "}",
        ]

    def _make_device_type_lines(self, device_type: DeviceType, index: int):
        config_var = f"device_config_{index}"
        lines = [
            f"esp_matter::endpoint::{device_type.namespace}::config_t {config_var}{{}};",
            f"esphome::matter::keep_state_after_restart({config_var});",
        ]

        light = self._light_variables.get(device_type.name)
        if light is not None and device_type.name != "on_off_light":
            self.global_includes.add(
                '#include "esphome/components/matter/matter_conversions.h"'
            )
            # Only used if Matter hasn't stored a level yet. Without it, the cluster starts at the minimum level.
            lines.append(
                f"{config_var}.level_control.current_level = nullable<uint8_t>("
                f"esphome::matter::conversion::to_matter::brightness({light}->remote_values.get_brightness()));"
            )
        if device_type.name in ("color_temperature_light", "extended_color_light"):
            if light is not None:
                traits_var = f"light_traits_{index}"
                lines.extend(
                    (
                        f"auto {traits_var} = {light}->get_traits();",
                        f"{config_var}.color_control_color_temperature.color_temp_physical_min_mireds = "
                        f"esphome::matter::conversion::to_matter::color_temperature({traits_var}.get_min_mireds());",
                        f"{config_var}.color_control_color_temperature.color_temp_physical_max_mireds = "
                        f"esphome::matter::conversion::to_matter::color_temperature({traits_var}.get_max_mireds());",
                    )
                )

        fan = self._fan_variables.get(device_type.name)
        if fan is not None:
            lines.append(
                f"{config_var}.fan_control.fan_mode_sequence = esphome::matter::fan_mode_sequence({fan});"
            )

        if CONF_BINARY_SENSOR_ID in self._config.get(device_type.conf_key, {}):
            lines.append(
                f"{config_var}.switch_cluster.features.momentary_switch_multi_press."
                f"multi_press_max = {MULTI_PRESS_MAX};"
            )

        # Configure cluster features
        for cluster in device_type.server_clusters:
            if not cluster.required:
                continue  # Non-required clusters must be created after the device_type
            lines.extend(
                self._make_fixed_attribute_lines(
                    cluster, f"{config_var}.{cluster.espm_namespace}"
                )
            )
            if flags := cluster.feature_flags_expression(
                self._enabled_features(cluster)
            ):
                lines.append(
                    f"{config_var}.{cluster.espm_namespace}.feature_flags = {flags};"
                )

        if cover := self._cover_variables.get(device_type.name):
            # After the feature flags, because it adds tilt to them.
            lines.append(
                f"esphome::matter::global_matter_component->configure_cover({cover}, {self._endpoint_id}, "
                f"{config_var}.window_covering);"
            )

        climate_ = self._climate_variables.get(device_type.name)
        if climate_ is not None:
            lines.append(
                f"esphome::matter::configure_thermostat({climate_}, {config_var}.thermostat);"
            )

        lines.extend(
            (
                f"if (esp_matter::endpoint::{device_type.namespace}::add(endpoint, &{config_var}) != ESP_OK)",
                "  return false;",
            )
        )
        if climate_ is not None:
            lines.extend(
                (
                    f"if (!esphome::matter::add_thermostat_limits({climate_}, endpoint))",
                    "  return false;",
                )
            )
        if fan is not None:
            # Before other features, so SpeedMax comes from the fan.
            lines.extend(
                (
                    f"if (!esphome::matter::add_fan_features(endpoint, {fan}))",
                    "  return false;",
                )
            )
        return lines

    async def _register_sensor_attribute(
        self, var, sensor_id: ID, sensor_attribute: SensorAttribute
    ):
        cluster = sensor_attribute.cluster
        attribute = sensor_attribute.attribute
        if cluster is None or attribute is None:
            raise cv.Invalid(
                f"sensor_attribute {sensor_attribute.conf_key} is not initialized"
            )

        self._cluster_configs[cluster.conf_key].created |= False
        for feature_name in sensor_attribute.features:
            self._cluster_configs[cluster.conf_key].enabled_features[feature_name] = (
                True
            )

        sensor = await cg.get_variable(sensor_id)
        converter = cg.RawExpression(
            f"esphome::matter::conversion::{sensor_attribute.converter}"
        )
        args = [sensor, self._endpoint_id, cluster.id, attribute.id, converter]
        if attribute.chip_setter is not None:
            self.global_includes.add(cluster.chip_include)
            args.append(cluster_attribute_setter(cluster, attribute))
        if sensor_attribute.sensor_type is BinarySensor:
            cg.add(var.register_binary_sensor_attribute(*args))
        else:
            cg.add(var.register_sensor_attribute(*args))

    def _make_cluster_lines(self, cluster: Cluster):
        """Build lines for a cluster not created by a device type."""
        cluster_ns = f"esp_matter::cluster::{cluster.espm_namespace}"

        config_var = f"{cluster.espm_namespace}_config"
        lines = [f"{cluster_ns}::config_t {config_var}{{}};"]
        if flags := cluster.feature_flags_expression(self._enabled_features(cluster)):
            lines.append(f"{config_var}.feature_flags = {flags};")
        lines.extend(self._make_fixed_attribute_lines(cluster, config_var))
        lines.extend(
            (
                f"if ({cluster_ns}::create(endpoint, &{config_var}, esp_matter::CLUSTER_FLAG_SERVER) == nullptr)",
                "  return false;",
            )
        )
        return lines

    def _make_build_callback(self) -> str:
        """ """
        lines = ["[](esp_matter::endpoint_t *endpoint) -> bool {"]

        for index, device_type in enumerate(self._device_types):
            lines.extend(self._make_device_type_lines(device_type, index))

        for cluster_key, cluster_config in self._cluster_configs.items():
            if not cluster_config.created:
                lines.extend(
                    self._make_cluster_lines(CLUSTERS_BY_CONF_KEY[cluster_key])
                )

        # Client clusters don't have attributes or features, so unlike server clusters they can all be created with the
        # generic create function. If the cluster already exists on the endpoint, this only adds the client flag.
        for cluster_id in sorted(self.client_cluster_ids):
            lines.extend(
                (
                    f"if (esp_matter::cluster::create(endpoint, {cluster_id}, esp_matter::CLUSTER_FLAG_CLIENT) == nullptr)",
                    "  return false;",
                )
            )

        for cluster_key in self._cluster_configs:
            cluster = CLUSTERS_BY_CONF_KEY[cluster_key]
            if cluster.has_choice_features:
                continue  # The features are already in the config, see Cluster.feature_flags_expression().
            features = self._enabled_features(cluster)
            if not features:
                continue
            cluster_var = f"{cluster.espm_namespace}_cluster"
            lines.extend(
                (
                    f"auto *{cluster_var} = esp_matter::cluster::get(endpoint, {cluster.id});",
                    f"if ({cluster_var} == nullptr)",
                    "  return false;",
                )
            )
            for feature in features:
                lines.extend(
                    self._make_add_feature_lines(cluster, feature, cluster_var)
                )

        if self.label is not None:
            label = cg.safe_exp(self.label)
            lines.append(
                f"esphome::matter::set_label_tag(endpoint, {self.number}, {label});"
            )
        elif self.number is not None:
            lines.append(f"esphome::matter::set_number_tag(endpoint, {self.number});")

        lines.extend(("return true;", "}"))
        return "\n".join(lines)

    def _enabled_features(self, cluster: Cluster) -> list[Feature]:
        """The enabled features of a cluster, in the order in which esp-matter accepts them.

        Some features can only be added after another one. For example, color_loop needs enhanced_hue. The other feature
        has a lower bit, except in icd_management, which only the root node uses.
        """
        enabled_features = self._cluster_configs[cluster.conf_key].enabled_features
        features = [
            feature
            for feature in cluster.features
            if enabled_features.get(feature.name, False)
        ]
        return sorted(features, key=lambda feature: feature.bit)


def _entity_name(config, entity_id: ID) -> str | None:
    """Find the name of an entity in the ESPHome config."""
    if isinstance(config, dict):
        if config.get(CONF_ID) == entity_id:
            return config.get(CONF_NAME)
        config = config.values()
    elif not isinstance(config, list):
        return None
    for value in config:
        if name := _entity_name(value, entity_id):
            return name
    return None


def set_endpoint_tags(endpoints: list[Endpoint], full_config: dict) -> None:
    """Tag endpoints that share a device type, because Matter requires a way to tell them apart.

    The tag holds the name of the ESPHome entity, which Home Assistant uses as the name of the endpoint.
    """
    device_types = Counter(
        conf_key for endpoint in endpoints for conf_key in endpoint.device_type_keys
    )
    number = 0
    for endpoint in endpoints:
        if all(device_types[conf_key] < 2 for conf_key in endpoint.device_type_keys):
            continue
        number += 1
        endpoint.number = number
        for entity_id in endpoint.entity_ids:
            if name := _entity_name(full_config, entity_id):
                # Matter allows 64 bytes.
                endpoint.label = name.encode()[:64].decode(errors="ignore")
                break


class EndpointRegistry:
    def __init__(self):
        self._endpoints: list[Endpoint] = []
        self._lookup: dict[int | ID, Endpoint] = {}

    def register(self, endpoint: Endpoint):
        self._endpoints.append(endpoint)
        self._lookup[endpoint.endpoint_id] = endpoint
        self._lookup[endpoint.config[CONF_ID]] = endpoint

    def lookup(self, endpoint_reference: int | ID) -> Endpoint:
        endpoint = self._lookup.get(endpoint_reference)
        if endpoint is None:
            raise cv.Invalid(f"Unknown Matter endpoint '{endpoint_reference}'")
        return endpoint

    def __iter__(self):
        return iter(self._endpoints)


def build_endpoints(matter_config: dict, full_config: Config) -> EndpointRegistry:
    """During validation an endpoint registry is built and stored in CORE.data["matter"]["endpoints"]."""
    endpoints = EndpointRegistry()
    for endpoint_id, endpoint_config in matter_config[CONF_ENDPOINTS].items():
        endpoints.register(Endpoint(endpoint_id, endpoint_config))

    # Register matter actions that might require specific features or client clusters to the endpoints.
    for action_type, action in iter_matter_actions(full_config):
        if action_type == "matter.send_event":
            cluster, event = get_event_from_config(action)
            endpoints.lookup(action[CONF_ENDPOINT]).register_usage(cluster, event)
        elif action_type == "matter.set_attribute":
            cluster, attribute = get_attribute_from_config(action)
            endpoints.lookup(action[CONF_ENDPOINT]).register_usage(cluster, attribute)
        elif action_type == "matter.send_command":
            cluster, _ = get_command_from_config(action)
            endpoints.lookup(action[CONF_ENDPOINT]).client_cluster_ids.add(cluster.id)
        elif action_type == "matter._send_command":
            endpoint = endpoints.lookup(action[CONF_ENDPOINT_ID])
            endpoint.client_cluster_ids.add(action[CONF_CLUSTER_ID])

    for endpoint in endpoints:
        endpoint.resolve()

    CORE.data.setdefault(CONF_MATTER, {})[CONF_ENDPOINTS] = endpoints
    return endpoints


async def register_endpoints(var, config: ConfigType):
    root_node = DEVICE_TYPES_BY_ID[22]
    global_includes = set()
    enabled_sdkconfig_clusters = {
        cluster.sdkconfig_option
        for cluster in root_node.server_clusters
        if cluster.required
    }
    enabled_sdkconfig_clusters.update(
        {
            "CONFIG_SUPPORT_BINDING_CLUSTER",
            "CONFIG_SUPPORT_TLS_CERTIFICATE_MANAGEMENT_CLUSTER",
            # A bug in esp_matter builds the LevelControl cluster unconditionally...
            "CONFIG_SUPPORT_LEVEL_CONTROL_CLUSTER",
            "CONFIG_SUPPORT_COLOR_CONTROL_CLUSTER",
            "CONFIG_SUPPORT_SCENES_CLUSTER",
        }
    )

    endpoints = CORE.data[CONF_MATTER][CONF_ENDPOINTS]
    set_endpoint_tags(list(endpoints), CORE.config)
    for endpoint in endpoints:
        await endpoint.register(var)
        global_includes.update(endpoint.global_includes)
        enabled_sdkconfig_clusters.update(endpoint.enabled_sdkconfig_options)

    # A device with Groups must have the Groupcast cluster on the root node, which esp-matter adds if this is enabled.
    if "CONFIG_SUPPORT_GROUPS_CLUSTER" in enabled_sdkconfig_clusters:
        enabled_sdkconfig_clusters.add("CONFIG_SUPPORT_GROUPCAST_CLUSTER")

    # Set sdkconfig options to compile the correct clusters.
    for cluster in CLUSTERS:
        sdkconfig_option = cluster.sdkconfig_option
        add_idf_sdkconfig_option(
            sdkconfig_option, sdkconfig_option in enabled_sdkconfig_clusters
        )

    # Compiles the callbacks of the Door Lock server in entities/locks.cpp.
    if "CONFIG_SUPPORT_DOOR_LOCK_CLUSTER" in enabled_sdkconfig_clusters:
        cg.add_define("USE_MATTER_DOOR_LOCK")

    for global_include in global_includes:
        cg.add_global(cg.RawStatement(global_include), prepend=True)
