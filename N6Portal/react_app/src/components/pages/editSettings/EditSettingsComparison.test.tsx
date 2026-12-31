import { render, screen } from '@testing-library/react';
import { IOrgConfig } from 'api/orgConfig/types';
import EditSettingsComparison from './EditSettingsComparison';

jest.mock('utils/useTypedIntl', () => ({
  useTypedIntl: () => ({
    messages: {
      signup_domain_label: 'Domain',
      signup_entity_label: 'Entity',
      edit_settings_notification_enabled_label: 'Notifications enabled',
      signup_lang_label: 'Language',
      edit_settings_header_users: 'Users',
      edit_settings_header_asns: 'ASNs',
      edit_settings_header_fqdns: 'FQDNs',
      edit_settings_header_ip_networks: 'IP networks',
      edit_settings_header_email_addresses_for_notifications: 'Notification emails',
      edit_settings_header_notification_times: 'Notification times',
      account_yes: 'Yes',
      account_no: 'No',
      none: 'None'
    }
  })
}));

const createCurrentSettings = (overrides: Partial<IOrgConfig> = {}): IOrgConfig => ({
  org_id: 'old-domain',
  actual_name: 'Old organisation',
  org_user_logins: ['old-user'],
  asns: [1, 2],
  fqdns: ['old.example.org'],
  ip_networks: ['192.0.2.0/24'],
  notification_enabled: false,
  notification_language: 'en',
  notification_emails: ['old@example.org'],
  notification_times: ['08:00'],
  post_accepted: null,
  update_info: null,
  ...overrides
});

describe('EditSettingsComparison', () => {
  it('renders singular values and translates boolean values', () => {
    const formData = new FormData();
    formData.append('org_id', 'new-domain');
    formData.append('notification_enabled', 'true');
    formData.append('notification_language', 'pl');

    render(<EditSettingsComparison currentSettings={createCurrentSettings()} newSettingsFormData={formData} />);

    expect(screen.getByText('Domain:')).toBeInTheDocument();
    expect(screen.getByText('old-domain')).toBeInTheDocument();
    expect(screen.getByText('new-domain')).toBeInTheDocument();
    expect(screen.getByText('None')).toBeInTheDocument();
    expect(screen.getByText('Yes')).toBeInTheDocument();
    expect(screen.getByText('en')).toBeInTheDocument();
    expect(screen.getByText('pl')).toBeInTheDocument();
  });

  it('renders added and removed values', () => {
    const formData = new FormData();
    formData.append('asns', '2,3');
    formData.append('notification_emails', 'new@example.com');

    render(
      <EditSettingsComparison
        currentSettings={createCurrentSettings({
          asns: [1, 2],
          notification_emails: ['old@example.com']
        })}
        newSettingsFormData={formData}
      />
    );

    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText('1')).toBeInTheDocument();
    expect(screen.getByText('new@example.com')).toBeInTheDocument();
    expect(screen.getByText('old@example.com')).toBeInTheDocument();
  });

  it('renders added and removed users', () => {
    const formData = new FormData();
    formData.append('added_user_logins', 'new-user,new-admin');
    formData.append('removed_user_logins', 'old-user');

    render(<EditSettingsComparison currentSettings={createCurrentSettings()} newSettingsFormData={formData} />);

    expect(screen.getByText('Users:')).toBeInTheDocument();
    expect(screen.getByText('new-user')).toBeInTheDocument();
    expect(screen.getByText('new-admin')).toBeInTheDocument();
    expect(screen.getByText('old-user')).toBeInTheDocument();
  });

  it('does not render fields without a known title', () => {
    const formData = new FormData();
    formData.append('unknown_field', 'unknown value');

    render(<EditSettingsComparison currentSettings={createCurrentSettings()} newSettingsFormData={formData} />);

    expect(screen.queryByText('unknown value')).not.toBeInTheDocument();
  });
});
