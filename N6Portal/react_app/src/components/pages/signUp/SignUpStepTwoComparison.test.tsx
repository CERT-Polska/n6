import { render, screen } from '@testing-library/react';
import SignUpStepTwoComparison from './SignUpStepTwoComparison';

jest.mock('utils/useTypedIntl', () => ({
  useTypedIntl: () => ({
    messages: {
      signup_domain_label: 'Domain',
      signup_entity_label: 'Entity',
      signup_email_label: 'Email',
      signup_position_label: 'Position',
      signup_fullName_label: 'Full name',
      signup_lang_label: 'Language',
      signup_notificationEmail_label: 'Notification emails',
      signup_asn_label: 'ASNs',
      signup_fqdn_label: 'FQDNs',
      signup_ipNetwork_label: 'IP networks'
    }
  })
}));

describe('SignUpStepTwoComparison', () => {
  it('renders singular form values', () => {
    const formData = new FormData();
    formData.append('org_id', 'example.org');
    formData.append('actual_name', 'Example organisation');
    formData.append('email', 'user@example.org');
    formData.append('notification_language', 'en');

    render(<SignUpStepTwoComparison formData={formData} />);

    expect(screen.getByText('Domain:')).toBeInTheDocument();
    expect(screen.getByText('example.org')).toBeInTheDocument();
    expect(screen.getByText('Entity:')).toBeInTheDocument();
    expect(screen.getByText('Example organisation')).toBeInTheDocument();
    expect(screen.getByText('Email:')).toBeInTheDocument();
    expect(screen.getByText('user@example.org')).toBeInTheDocument();
    expect(screen.getByText('Language:')).toBeInTheDocument();
    expect(screen.getByText('en')).toBeInTheDocument();
  });

  it('renders multiple form values as added differences', () => {
    const formData = new FormData();
    formData.append('notification_emails', 'one@example.org,two@example.org');
    formData.append('asns', '123,456');
    formData.append('fqdns', 'example.org,example.net');
    formData.append('ip_networks', '192.0.2.0/24');

    render(<SignUpStepTwoComparison formData={formData} />);

    expect(screen.getByText('Notification emails:')).toBeInTheDocument();
    expect(screen.getByText('one@example.org')).toBeInTheDocument();
    expect(screen.getByText('two@example.org')).toBeInTheDocument();
    expect(screen.getByText('123')).toBeInTheDocument();
    expect(screen.getByText('456')).toBeInTheDocument();
    expect(screen.getByText('example.org')).toBeInTheDocument();
    expect(screen.getByText('example.net')).toBeInTheDocument();
    expect(screen.getByText('192.0.2.0/24')).toBeInTheDocument();

    expect(document.querySelector('.form-comparison-added')).toBeInTheDocument();
  });

  it('does not render unknown or empty fields', () => {
    const formData = new FormData();
    formData.append('unknown_field', 'unknown value');
    formData.append('email', '');

    render(<SignUpStepTwoComparison formData={formData} />);

    expect(screen.queryByText('unknown value')).not.toBeInTheDocument();
    expect(screen.queryByText('Email:')).not.toBeInTheDocument();
  });
});
