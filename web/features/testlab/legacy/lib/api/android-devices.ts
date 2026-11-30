import { apiClient } from "./client";

export interface AndroidDeviceInfo {
  serial: string;
  state: "device" | "unauthorized" | "offline" | string;
  model?: string | null;
  product?: string | null;
  device?: string | null;
  usb?: string | null;
  transport_id?: string | null;
  raw: string;
}

export interface AndroidDeviceListResponse {
  available: boolean;
  error: string | null;
  devices: AndroidDeviceInfo[];
}

export async function listAndroidDevices(): Promise<AndroidDeviceListResponse> {
  const response = await apiClient.get<{ data: AndroidDeviceListResponse }>(
    `/android/devices`
  );
  return response.data;
}
