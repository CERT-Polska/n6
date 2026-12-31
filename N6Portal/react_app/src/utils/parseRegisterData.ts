import { IStepTwoForm } from 'components/pages/signUp/SignUpStepTwo';
import { convertArrayToString } from 'utils/convertFormData';
import { normalizeFieldArrayValues } from 'utils/fieldArrayValues';

export const getParsedRegisterData = (data: IStepTwoForm): Record<keyof IStepTwoForm, string> => {
  const { notification_emails, asns, fqdns, ip_networks, notification_language, ...rest } = data;

  return {
    ...rest,
    notification_language: notification_language || '',
    notification_emails: convertArrayToString(normalizeFieldArrayValues(notification_emails)),
    asns: convertArrayToString(normalizeFieldArrayValues(asns)),
    fqdns: convertArrayToString(normalizeFieldArrayValues(fqdns)),
    ip_networks: convertArrayToString(normalizeFieldArrayValues(ip_networks))
  };
};
