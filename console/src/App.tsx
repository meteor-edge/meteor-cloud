import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";

import { ProtectedRoute } from "@/auth/ProtectedRoute";
import { Loading } from "@/components/ui/loading";
import { AppLayout } from "@/layouts/AppLayout";
import { AuthLayout } from "@/layouts/AuthLayout";
import { LoginPage } from "@/pages/auth/LoginPage";
import { RegisterPage } from "@/pages/auth/RegisterPage";
import { HealthPage } from "@/pages/HealthPage";
import { LandingPage } from "@/pages/LandingPage";
import { ArtifactsPage } from "@/pages/artifacts/ArtifactsPage";
import { ArtifactVersionsPage } from "@/pages/artifacts/ArtifactVersionsPage";
import { NewAppPage } from "@/pages/artifacts/NewAppPage";
import { StackBuilderPage } from "@/pages/artifacts/StackBuilderPage";
import { DashboardPage } from "@/pages/dashboards/DashboardPage";
import { DashboardsPage } from "@/pages/dashboards/DashboardsPage";
import { DeploymentDetailPage } from "@/pages/deployments/DeploymentDetailPage";
import { DeploymentsPage } from "@/pages/deployments/DeploymentsPage";
import { EndpointsPage } from "@/pages/endpoints/EndpointsPage";
import { SoftwareDetailPage } from "@/pages/fleet/SoftwareDetailPage";
import { DeviceDetailPage } from "@/pages/fleet/DeviceDetailPage";
import { DeviceGroupDetailPage } from "@/pages/fleet/DeviceGroupDetailPage";
import { DeviceGroupsPage } from "@/pages/fleet/DeviceGroupsPage";
import { DevicesPage } from "@/pages/fleet/DevicesPage";
import { DeviceTypeDetailPage } from "@/pages/fleet/DeviceTypeDetailPage";
import { DeviceTypesPage } from "@/pages/fleet/DeviceTypesPage";
import { ApiKeysPage } from "@/pages/fleet/ApiKeysPage";
import { DataExportPage } from "@/pages/organizations/DataExportPage";
import { MqttTestPage } from "@/pages/fleet/MqttTestPage";
import { OrganizationCreatePage } from "@/pages/organizations/OrganizationCreatePage";
import { OrganizationListPage } from "@/pages/organizations/OrganizationListPage";
import { AssistantSettingsPage } from "@/pages/organizations/AssistantSettingsPage";
import { AuditLogPage } from "@/pages/organizations/AuditLogPage";
import { MemberAccessPage } from "@/pages/organizations/MemberAccessPage";
import { OrganizationMembersPage } from "@/pages/organizations/OrganizationMembersPage";
import { OrganizationOverviewPage } from "@/pages/organizations/OrganizationOverviewPage";
import { OrganizationSettingsPage } from "@/pages/organizations/OrganizationSettingsPage";
import { HubAppPage } from "@/pages/hub/HubAppPage";
import { HubPage } from "@/pages/hub/HubPage";
import { HubPublishPage } from "@/pages/hub/HubPublishPage";
import { ImagesPage } from "@/pages/images/ImagesPage";
import { RegistrySettingsPage } from "@/pages/organizations/RegistrySettingsPage";
import { TeamDetailPage } from "@/pages/organizations/TeamDetailPage";
import { TeamsPage } from "@/pages/organizations/TeamsPage";
import { AlertsPage } from "@/pages/rules/AlertsPage";
import { ChannelsPage } from "@/pages/rules/ChannelsPage";
import { DeviceHealthPage } from "@/pages/rules/DeviceHealthPage";
import { RuleEditorPage } from "@/pages/rules/RuleEditorPage";
import { RulesPage } from "@/pages/rules/RulesPage";

// The docs bundle all of docs/: loaded only when opened.
const DocsPage = lazy(() => import("@/docs/DocsPage"));

export function App() {
  return (
    <Routes>
      <Route element={<AuthLayout />}>
        <Route path="login" element={<LoginPage />} />
        <Route path="register" element={<RegisterPage />} />
      </Route>

      {/* Docs use the full page: no console sidebar or header, only a way back. */}
      <Route
        path="docs/*"
        element={
          <Suspense fallback={<Loading label="Loading docs…" className="min-h-[60vh]" />}>
            <DocsPage />
          </Suspense>
        }
      />

      <Route element={<AppLayout />}>
        <Route index element={<LandingPage />} />
        <Route path="system-health" element={<HealthPage />} />
        <Route path="health" element={<Navigate to="/system-health" replace />} />
        <Route
          path="organizations"
          element={
            <ProtectedRoute>
              <OrganizationListPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/new"
          element={
            <ProtectedRoute>
              <OrganizationCreatePage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId"
          element={
            <ProtectedRoute>
              <OrganizationOverviewPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/members"
          element={
            <ProtectedRoute>
              <OrganizationMembersPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/members/:membershipId/access"
          element={
            <ProtectedRoute>
              <MemberAccessPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/audit-log"
          element={
            <ProtectedRoute>
              <AuditLogPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/alerts"
          element={
            <ProtectedRoute>
              <AlertsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/dashboards"
          element={
            <ProtectedRoute>
              <DashboardsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/dashboards/:dashboardId"
          element={
            <ProtectedRoute>
              <DashboardPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/device-health"
          element={
            <ProtectedRoute>
              <DeviceHealthPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/channels"
          element={
            <ProtectedRoute>
              <ChannelsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/rules"
          element={
            <ProtectedRoute>
              <RulesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/rules/:ruleId"
          element={
            <ProtectedRoute>
              <RuleEditorPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/teams"
          element={
            <ProtectedRoute>
              <TeamsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/teams/:teamId"
          element={
            <ProtectedRoute>
              <TeamDetailPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/settings"
          element={
            <ProtectedRoute>
              <OrganizationSettingsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/devices"
          element={
            <ProtectedRoute>
              <DevicesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/devices/:deviceId"
          element={
            <ProtectedRoute>
              <DeviceDetailPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/devices/:deviceId/software/:softwareId"
          element={
            <ProtectedRoute>
              <SoftwareDetailPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/device-types"
          element={
            <ProtectedRoute>
              <DeviceTypesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/device-groups"
          element={
            <ProtectedRoute>
              <DeviceGroupsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/device-groups/:groupId"
          element={
            <ProtectedRoute>
              <DeviceGroupDetailPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/device-types/:typeId"
          element={
            <ProtectedRoute>
              <DeviceTypeDetailPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/artifacts"
          element={
            <ProtectedRoute>
              <ArtifactsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/artifacts/new"
          element={
            <ProtectedRoute>
              <NewAppPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/artifacts/stacks/new"
          element={
            <ProtectedRoute>
              <StackBuilderPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/artifacts/:kind/:name"
          element={
            <ProtectedRoute>
              <ArtifactVersionsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/deployments"
          element={
            <ProtectedRoute>
              <DeploymentsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/deployments/:deploymentId"
          element={
            <ProtectedRoute>
              <DeploymentDetailPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/endpoints"
          element={
            <ProtectedRoute>
              <EndpointsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/mqtt"
          element={
            <ProtectedRoute>
              <MqttTestPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/data-export"
          element={
            <ProtectedRoute>
              <DataExportPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/assistant"
          element={
            <ProtectedRoute>
              <AssistantSettingsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/api-keys"
          element={
            <ProtectedRoute>
              <ApiKeysPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/hub"
          element={
            <ProtectedRoute>
              <HubPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/hub/:slug"
          element={
            <ProtectedRoute>
              <HubAppPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/hub/publish/new"
          element={
            <ProtectedRoute>
              <HubPublishPage key="new" />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/hub/:slug/edit"
          element={
            <ProtectedRoute>
              <HubPublishPage key="edit" />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/images"
          element={
            <ProtectedRoute>
              <ImagesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/registry"
          element={
            <ProtectedRoute>
              <RegistrySettingsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="organizations/:organizationId/enrollment"
          element={<Navigate to="../api-keys" replace />}
        />
        <Route
          path="organizations/:organizationId/registration-tokens"
          element={<Navigate to="../devices" replace />}
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
