import { FC } from 'react';
import { useTypedIntl } from 'utils/useTypedIntl';
import { ElementsComparisonDifferences } from 'components/forms/FormComparisonComponents';

interface IProps {
  formData: FormData;
}

const singularValueAllowedFields = [
  'org_id',
  'actual_name',
  'email',
  'submitter_title',
  'submitter_firstname_and_surname',
  'notification_language'
];

const multipleValueAllowedFields = ['notification_emails', 'asns', 'fqdns', 'ip_networks'];

const SignUpStepTwoComparison: FC<IProps> = ({ formData }) => {
  const { messages } = useTypedIntl();

  const titles = {
    org_id: messages.signup_domain_label,
    actual_name: messages.signup_entity_label,
    email: messages.signup_email_label,
    submitter_title: messages.signup_position_label,
    submitter_firstname_and_surname: messages.signup_fullName_label,
    notification_language: messages.signup_lang_label,
    notification_emails: messages.signup_notificationEmail_label,
    asns: messages.signup_asn_label,
    fqdns: messages.signup_fqdn_label,
    ip_networks: messages.signup_ipNetwork_label
  };

  return (
    <div className="form-comparison" style={{ overflow: 'auto' }}>
      {Array.from(formData.entries()).map(([formKey, formValue]) => {
        const label = titles[formKey as keyof typeof titles];
        if (label === undefined || !formValue) return;

        if (singularValueAllowedFields.includes(formKey))
          return (
            <>
              <div className="form-comparison-header">{`${label}: `}</div>
              <div className="form-comparison-arrow-row">
                <div>{formValue.toString()}</div>
              </div>
            </>
          );
        if (multipleValueAllowedFields.includes(formKey))
          return <ElementsComparisonDifferences label={label} added={formValue.toString().split(',')} removed={null} />;
        return;
      })}
    </div>
  );
};

export default SignUpStepTwoComparison;
