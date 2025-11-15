import { useState, useContext } from 'react';
import { Tabs, Tab, Card } from 'react-bootstrap';
import { AuthContext } from '../../context/AuthContext';
import { ConfigContext } from '../../context/ConfigContext';

import ConfigurationSidebar from '../Detection/ConfigurationSidebar';
import SessionControls from '../Detection/SessionControls';
import StatisticsPanel from './StatisticsPanel';
import LiveResultsPanel from '../Detection/LiveResultsPanel';
import LogsViewer from './LogsViewer';
import HelpSection from '../common/HelpSection';

import VideoUpload from '../Detection/VideoUpload';
import RTSPStream from '../Detection/RTSPStream';
import WebcamLive from '../Detection/WebcamLive';

import '../Dashboard/Dashboard.css';

/**
 * Enhanced Dashboard with Live, Upload, and RTSP options
 */
const Dashboard = () => {
  const { user, logout } = useContext(AuthContext);
  const { config, updateConfig } = useContext(ConfigContext);

  const [activeTab, setActiveTab] = useState('upload');
  const [sessionId] = useState(() => `session_${Date.now()}`);
  const [liveResults, setLiveResults] = useState([]);

  const handleDetectionComplete = (results) => {
    if (results && results.length > 0) {
      setLiveResults((prev) => [...results, ...prev].slice(0, 50));
    }
  };

  return (
    <div className="dashboard">
      {/* Header */}
      <nav className="navbar navbar-dark bg-dark sticky-top">
        <div className="container-fluid">
          <span className="navbar-brand fs-5">
            🚗 Smart Nighttime License Plate Detection
          </span>
          <div className="d-flex align-items-center gap-3">
            <span className="badge bg-info">{user?.username}</span>
            <button className="btn btn-outline-light btn-sm" onClick={logout}>
              Logout
            </button>
          </div>
        </div>
      </nav>

      {/* Main Content */}
      <div className="container-fluid dashboard-content py-4">
        <div className="row g-3">
          {/* Left Sidebar - Configuration */}
          <div className="col-lg-2 col-md-3">
            <ConfigurationSidebar
              config={config}
              onConfigChange={updateConfig}
            />
          </div>

          {/* Center - Video Detection & Controls */}
          <div className="col-lg-7 col-md-9">
            <Tabs activeKey={activeTab} onSelect={(k) => setActiveTab(k)} className="mb-3">
              {/* Upload Video */}
              <Tab eventKey="upload" title="📤 Upload Video">
                <VideoUpload />
              </Tab>

              {/* Webcam */}
              <Tab eventKey="webcam" title="📷 Webcam">
                <WebcamLive 
                  sessionId={sessionId}
                  onDetectionComplete={handleDetectionComplete}
                />
              </Tab>

              {/* RTSP/CCTV Stream */}
              <Tab eventKey="rtsp" title="📡 RTSP Stream">
                <RTSPStream />
              </Tab>
            </Tabs>
          </div>

          {/* Right - Live Results & Help */}
          <div className="col-lg-3 col-md-12">
            <div className="d-flex flex-column gap-3">
              <LiveResultsPanel results={liveResults} />
              <HelpSection />
            </div>
          </div>
        </div>

        {/* Full Width - Logs Viewer */}
        <div className="row mt-4">
          <div className="col-12">
            <LogsViewer />
          </div>
        </div>
      </div>
    </div>
  );
};

export default Dashboard;
