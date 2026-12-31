import { convertArrayToArrayOfObjects } from 'utils/convertFormData';
import { IOrgConfig, IUpdateInfo } from 'api/orgConfig/types';
import { TEditSettingsForm } from 'components/pages/editSettings/EditSettingsForm';
import { convertArrayToStringWithoutEmptyValues } from 'utils/convertFormData';
import { normalizeFieldArrayValues } from 'utils/fieldArrayValues';

export const prepareDefaultValues = (data: IOrgConfig): TEditSettingsForm => {
  const {
    org_user_logins,
    notification_emails,
    notification_times,
    asns,
    fqdns,
    ip_networks,
    update_info: _update_info,
    post_accepted: _post_accepted,
    ...rest
  } = data;

  return {
    ...rest,
    org_user_logins: convertArrayToArrayOfObjects(org_user_logins, true),
    asns: convertArrayToArrayOfObjects(asns, true),
    fqdns: convertArrayToArrayOfObjects(fqdns, true),
    ip_networks: convertArrayToArrayOfObjects(ip_networks, true),
    notification_emails: convertArrayToArrayOfObjects(notification_emails, true),
    notification_times: convertArrayToArrayOfObjects(notification_times, true),
    additional_comment: ''
  };
};

export const prepareUpdatedValues = (data: IUpdateInfo, org_user_logins: string[] = []): Partial<TEditSettingsForm> => {
  const {
    update_request_time: _update_request_time,
    requesting_user: _requesting_user,
    added_user_logins,
    removed_user_logins,
    ...rest
  } = data;
  const updatedEntries: Partial<TEditSettingsForm> = {};

  // Handle special case for user logins
  if ((added_user_logins && added_user_logins.length > 0) || (removed_user_logins && removed_user_logins.length > 0)) {
    // Get the base user logins from the default values
    const baseUserLogins = org_user_logins as string[];

    // Add new users and remove deleted ones
    const updatedUserLogins = [...baseUserLogins, ...(added_user_logins || [])].filter(
      (login) => !(removed_user_logins || []).includes(login)
    );

    updatedEntries.org_user_logins = convertArrayToArrayOfObjects(updatedUserLogins);
  }

  Object.entries(rest).forEach(([key, value]) => {
    // Skip org_user_logins as it's handled above
    if (key === 'org_user_logins') return;
    // replace the notification_addresses key to match notification_emails and simplify logic
    const parsedKey = key === 'notification_addresses' ? 'notification_emails' : (key as keyof TEditSettingsForm);
    const parsedValue = value instanceof Array ? convertArrayToArrayOfObjects(value) : value;
    updatedEntries[parsedKey] = parsedValue as any;
  });

  return updatedEntries;
};

export const normalizeSettingsValues = (data: TEditSettingsForm): TEditSettingsForm => ({
  ...data,
  org_user_logins: normalizeFieldArrayValues(data.org_user_logins),
  notification_emails: normalizeFieldArrayValues(data.notification_emails),
  notification_times: normalizeFieldArrayValues(data.notification_times),
  asns: normalizeFieldArrayValues(data.asns),
  fqdns: normalizeFieldArrayValues(data.fqdns),
  ip_networks: normalizeFieldArrayValues(data.ip_networks)
});

export const parseSubmitData = (data: TEditSettingsForm, defaultValues: TEditSettingsForm): Record<string, string> => {
  const normalizedData = normalizeSettingsValues(data);
  const normalizedDefaults = normalizeSettingsValues(defaultValues);
  const allowedFields = [
    'actual_name',
    'notification_language',
    'notification_emails',
    'notification_times',
    'asns',
    'fqdns',
    'ip_networks',
    'notification_enabled',
    'additional_comment'
  ];

  const editedEntries = Object.entries(normalizedData)
    .filter(([key, value]) => {
      if (!allowedFields.includes(key)) return false;

      const defaultValue = normalizedDefaults[key as keyof TEditSettingsForm];

      return value instanceof Array && defaultValue instanceof Array
        ? convertArrayToStringWithoutEmptyValues(value) !== convertArrayToStringWithoutEmptyValues(defaultValue)
        : value !== defaultValue;
    })
    .map(([key, value]) => [key, value instanceof Array ? convertArrayToStringWithoutEmptyValues(value) : `${value}`]);

  const addedUserLogins = normalizedData.org_user_logins
    .filter((user) => !normalizedDefaults.org_user_logins.some((defaultUser) => defaultUser.value === user.value))
    .map((user) => user.value);

  const removedUserLogins = normalizedDefaults.org_user_logins
    .filter((defaultUser) => !normalizedData.org_user_logins.some((user) => user.value === defaultUser.value))
    .map((user) => user.value);

  if (addedUserLogins.length > 0) {
    editedEntries.push(['added_user_logins', addedUserLogins.join(',')]);
  }

  if (removedUserLogins.length > 0) {
    editedEntries.push(['removed_user_logins', removedUserLogins.join(',')]);
  }

  return Object.fromEntries(editedEntries);
};

export const getMissingFields = (
  defaultValues: Array<Record<'value', string>>,
  updatedValues: Array<Record<'value', string>>,
  appendIndex?: boolean // custom index is used in FieldArray insert() method
): Array<Record<'value' | 'id', string>> => {
  return defaultValues
    .filter((fieldA) => updatedValues.every((fieldB) => fieldA.value && fieldB.value !== fieldA.value))
    .map((field, id) => ({
      ...field,
      id: appendIndex ? `${defaultValues.findIndex((f) => f.value === field.value)}` : `${id}`
    }));
};

export const getUpdatedFields = (
  defaultValues: Array<Record<'value', string>>,
  updatedValues?: Array<Record<'value', string>>
): Array<Record<'value', string>> => {
  if (!updatedValues || !defaultValues) return []; // NOTE: Boolean([]) is always true so this only checks for defined updatedValues
  return updatedValues.filter((fieldA) => !defaultValues.some((fieldB) => fieldA.value === fieldB.value));
};
